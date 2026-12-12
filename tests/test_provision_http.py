import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from phone_manager.provision_http import create_app, Clients, ProvisionProcess, settings, MAX_FILE
from phone_manager.access_log import AccessLog, outcome
from tests.test_manager import Base, MAC, ADDR


class ProvisionHTTPTests(Base):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {'PROVISION_HTTP_ENABLED': 'true',
            'PROVISION_URL': 'http://provisioning.example.invalid/', 'VOICE_CIDR': '192.0.2.0/24',
            'PROVISION_HTTP_ALLOWED_CIDRS': '192.0.2.0/24', 'PROVISION_HTTP_TRUSTED_PROXIES': ''})
        env.start()
        self.addCleanup(env.stop)
        (self.root / (MAC + '.cfg')).symlink_to('staff.cfg')
        self.app = create_app(self.m)
        self.client = self.app.test_client()

    def get(self, path=None, method='GET', ip=ADDR[0], headers=None):
        r = self.client.open(path or '/' + MAC + '.cfg', method=method,
                             environ_overrides={'REMOTE_ADDR': ip}, headers=headers or {}, buffered=True)
        r.close()
        return r

    def rows(self):
        with self.m.connect() as c:
            return c.execute('SELECT a.*,h.* FROM audit a JOIN http_requests h ON a.id=h.audit_id ORDER BY a.id').fetchall()

    def test_direct_ip_and_hostname_serve_existing_link_and_audit_profile(self):
        for host in ('192.0.2.5:8080', 'provisioning.example.invalid'):
            r = self.get(headers={'Host': host})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.data, b'SECRET-CONFIG-PASSWORD')
        row = self.rows()[-1]
        self.assertEqual(row['actor'], 'listener_http')
        self.assertEqual(row['profile'], 'staff')
        self.assertEqual(row['target'], 'staff.cfg')
        self.assertEqual(row['path'], '/' + MAC + '.cfg')
        self.assertEqual(row['ip'], ADDR[0])
        self.assertEqual(row['delivery'], 'complete')
        self.assertEqual(row['bytes'], len(b'SECRET-CONFIG-PASSWORD'))
        self.assertEqual(self.sent, [])
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM attempts').fetchone()[0], 0)

    def test_model_link_chain_boot_directory_head_and_missing(self):
        (self.root / 'initial.cfg').symlink_to('staff.cfg')
        (self.root / 'y000000000066.cfg').symlink_to('initial.cfg')
        (self.root / 'y000000000000.boot').write_text('#!version:1.0.0.1')
        (self.root / 'directories').mkdir()
        (self.root / 'directories/staff.xml').write_text('<directory/>')
        for path in ('/y000000000066.cfg', '/y000000000000.boot', '/directories/staff.xml'):
            self.assertEqual(self.get(path).status_code, 200)
        self.assertEqual(self.get(method='HEAD').data, b'')
        self.assertEqual(self.rows()[-1]['bytes'], 0)
        self.assertEqual(self.get('/missing.cfg').status_code, 404)
        self.assertEqual(self.rows()[-1]['status'], 404)

    def test_external_links_hidden_files_traversal_and_writes_rejected(self):
        (self.base / 'outside.cfg').write_text('OUTSIDE SECRET')
        (self.root / 'escape.cfg').symlink_to(self.base / 'outside.cfg')
        (self.root / 'loop.cfg').symlink_to('loop.cfg')
        (self.root / 'settings.json').write_text('PRIVATE JSON')
        for path in ('/escape.cfg', '/loop.cfg', '/../outside.cfg', '/%2e%2e/outside.cfg',
                     '/.private.cfg', '/settings.json', '/', '/directories/'):
            with self.subTest(path=path):
                r = self.get(path)
                self.assertIn(r.status_code, (403, 404))
                self.assertNotIn(b'SECRET', r.data)
                self.assertNotIn(b'PRIVATE', r.data)
        for method in ('POST', 'PUT', 'DELETE'):
            self.assertEqual(self.get(method=method).status_code, 405)
        self.assertEqual((self.root / 'staff.cfg').read_text(), 'SECRET-CONFIG-PASSWORD')

    def test_oversize_regular_file_and_fifo_are_not_served(self):
        with patch('phone_manager.provision_http.MAX_FILE', 3):
            self.assertEqual(self.get().status_code, 403)
        os.mkfifo(self.root / 'pipe.cfg')
        self.assertEqual(self.get('/pipe.cfg').status_code, 403)

    def test_direct_spoofing_cannot_bypass_client_cidr(self):
        r = self.get(ip='198.51.100.9', headers={'X-Forwarded-For': ADDR[0]})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.rows()[-1]['ip'], '198.51.100.9')
        r = self.get(headers={'X-Forwarded-For': '198.51.100.9'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.rows()[-1]['ip'], ADDR[0])

    def test_explicit_proxy_trust_uses_last_forwarded_ip_and_rejects_public(self):
        with patch.dict(os.environ, {'PROVISION_HTTP_TRUSTED_PROXIES': '198.51.100.10/32'}):
            self.client = create_app(self.m).test_client()
        r = self.get(ip='198.51.100.10', headers={'X-Forwarded-For': '203.0.113.7, ' + ADDR[0]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.rows()[-1]['ip'], ADDR[0])
        self.assertEqual(self.get(ip='198.51.100.10').status_code, 403)
        self.assertEqual(self.get(ip='198.51.100.10', headers={'X-Forwarded-For': '203.0.113.7'}).status_code, 403)

    def test_proxy_only_delegates_client_policy_and_blocks_direct_clients(self):
        with patch.dict(os.environ, {'PROVISION_HTTP_PROXY_ONLY': 'true',
                                     'PROVISION_HTTP_TRUSTED_PROXIES': '198.51.100.10',
                                     'PROVISION_HTTP_ALLOWED_CIDRS': ''}):
            self.client = create_app(self.m).test_client()
        forwarded = {'X-Forwarded-For': '203.0.113.42'}
        self.assertEqual(self.get().status_code, 403)
        self.assertEqual(self.get(headers=forwarded).status_code, 403)
        self.assertEqual(self.get(ip='198.51.100.10').status_code, 403)
        self.assertEqual(self.get(ip='198.51.100.10', headers=forwarded).status_code, 200)
        self.assertEqual(self.rows()[-1]['ip'], '203.0.113.42')

    def test_proxy_only_requires_specific_proxy_and_no_conflicting_policy(self):
        with patch.dict(os.environ, {'PROVISION_HTTP_PROXY_ONLY': 'true',
                                     'PROVISION_HTTP_TRUSTED_PROXIES': 'caddy'}):
            with self.assertRaises(ValueError):
                Clients()
            os.environ.pop('PROVISION_HTTP_ALLOWED_CIDRS')
            for value in ('', '0.0.0.0/0', '198.51.100.0/24'):
                os.environ['PROVISION_HTTP_TRUSTED_PROXIES'] = value
                with self.assertRaises(ValueError):
                    Clients()
            os.environ['PROVISION_HTTP_TRUSTED_PROXIES'] = 'caddy'
            clients = Clients()
            with patch('phone_manager.provision_http.socket.getaddrinfo', side_effect=OSError):
                self.assertFalse(clients.identify(ADDR[0], ADDR[0])[1])

    def test_docker_proxy_name_resolution_and_failure(self):
        with patch.dict(os.environ, {'PROVISION_HTTP_TRUSTED_PROXIES': 'caddy'}):
            clients = Clients()
        resolved = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.51.100.10', 0))]
        with patch('phone_manager.provision_http.socket.getaddrinfo', return_value=resolved):
            self.assertEqual(clients.identify('198.51.100.10', ADDR[0]), (ADDR[0], True))
        clients.deadline = 0
        with patch('phone_manager.provision_http.socket.getaddrinfo', side_effect=OSError):
            self.assertEqual(clients.identify('198.51.100.10', ADDR[0]), ('198.51.100.10', False))

    def test_no_headers_queries_or_config_body_in_database(self):
        self.get('/' + MAC + '.cfg?password=QUERY-SECRET', headers={'Authorization': 'Bearer HEADER-SECRET'})
        with self.m.connect() as c:
            dump = '\n'.join(c.iterdump())
        for secret in ('SECRET-CONFIG-PASSWORD', 'QUERY-SECRET', 'HEADER-SECRET'):
            self.assertNotIn(secret, dump)

    def test_interrupted_stream_does_not_claim_complete(self):
        r = self.client.get('/' + MAC + '.cfg', environ_overrides={'REMOTE_ADDR': ADDR[0]}, buffered=False)
        r.close()
        row = self.rows()[-1]
        self.assertEqual(row['delivery'], 'interrupted')
        self.assertIn('interrupted', outcome('GET', 200, row['actor'], row['delivery']))

    def test_audit_failure_fails_closed_without_sending_config(self):
        with patch.object(self.m, 'connect', side_effect=OSError):
            r = self.get()
        self.assertEqual(r.status_code, 503)
        self.assertNotIn(b'SECRET', r.data)

    def test_disabled_server_and_process_supervision(self):
        with patch.dict(os.environ, {'PROVISION_HTTP_ENABLED': 'false'}):
            with self.assertRaises(ValueError):
                create_app(self.m)
            with patch('phone_manager.provision_http.subprocess.Popen') as popen:
                with ProvisionProcess(self.m):
                    pass
                popen.assert_not_called()
        with patch('phone_manager.provision_http.subprocess.Popen') as popen:
            child = popen.return_value
            child.poll.return_value = None
            with ProvisionProcess(self.m) as process:
                self.assertIn('phone_manager.provision_http:create_app()', popen.call_args.args[0])
                child.poll.return_value = 1
                with self.assertRaises(RuntimeError):
                    process.heartbeat()
                child.poll.return_value = None
            child.terminate.assert_called_once()

    def test_existing_http_log_schema_migrates_without_losing_rows(self):
        with self.m.connect() as c:
            c.execute('DROP TABLE http_requests')
            c.execute('CREATE TABLE http_requests(digest TEXT PRIMARY KEY, audit_id INTEGER NOT NULL UNIQUE, ip TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, status INTEGER NOT NULL, bytes INTEGER NOT NULL)')
            c.execute("INSERT INTO http_requests VALUES('older',123,'192.0.2.204','GET','/older.cfg',200,42)")
        AccessLog(self.m)
        with self.m.connect() as c:
            row = c.execute("SELECT * FROM http_requests WHERE digest='older'").fetchone()
            self.assertEqual(row['bytes'], 42)
            self.assertIsNone(row['delivery'])
            self.assertIsNone(row['target'])
        self.assertEqual(self.get().status_code, 200)

    def test_subdirectory_provision_url(self):
        with patch.dict(os.environ, {'PROVISION_URL': 'http://provisioning.example.invalid/phones/'}):
            self.client = create_app(self.m).test_client()
        self.assertEqual(self.get('/phones/' + MAC + '.cfg').status_code, 200)
        self.assertEqual(self.get('/' + MAC + '.cfg').status_code, 404)

class DirectManagementTests(Base):
    def test_http_requires_opt_in_and_keeps_login_csrf(self):
        from phone_manager.web import create_app as management_app
        from werkzeug.security import generate_password_hash
        auth = {'username': 'admin', 'password_hash': generate_password_hash('test-password-only', method='pbkdf2:sha256:1000'), 'session_key': 'a' * 96}
        with patch.dict(os.environ, {'ALLOW_HTTP_MANAGEMENT': 'false'}):
            with self.assertRaises(ValueError):
                management_app(self.m, auth, 'http://192.0.2.10:8088')
        with patch.dict(os.environ, {'ALLOW_HTTP_MANAGEMENT': 'true'}):
            app = management_app(self.m, auth, 'http://192.0.2.10:8088')
        client = app.test_client()
        page = client.get('/login', base_url='http://192.0.2.10:8088')
        self.assertIn('unencrypted HTTP', page.get_data(as_text=True))
        cookie = page.headers['Set-Cookie']
        self.assertIn('phone-manager-lan=', cookie)
        self.assertNotIn('__Host-', cookie)
        self.assertNotIn('; Secure', cookie)
        self.assertIn('HttpOnly', cookie)
        with client.session_transaction(base_url='http://192.0.2.10:8088') as session:
            token = session['csrf']
        data = {'username': 'admin', 'password': 'test-password-only', 'csrf': token}
        self.assertEqual(client.post('/login', data=data, base_url='http://192.0.2.10:8088', headers={'Origin': 'http://evil.example'}).status_code, 403)
        self.assertEqual(client.post('/login', data=data, base_url='http://192.0.2.10:8088', headers={'Origin': 'http://192.0.2.10:8088'}).status_code, 302)
        self.assertEqual(client.get('/', base_url='http://192.0.2.10:8088').status_code, 200)
