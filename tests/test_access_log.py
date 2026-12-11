import concurrent.futures
import json
import os
from pathlib import Path
import time
import tempfile
import shutil
from unittest.mock import patch

from phone_manager.access_log import AccessLog, LOGGER, MAX_LINE, outcome
from tests.test_manager import Base, MAC, ADDR
from tests import test_web


class AccessLogTests(Base):
    def setUp(self):
        super().setUp()
        self.logs = self.base / 'logs'
        self.logs.mkdir()
        self.log = self.logs / 'access.log'
        self.reader = AccessLog(self.m, self.logs)

    def record(self, path=None, status=200, **extra):
        e = {'logger': LOGGER, 'ts': time.time(), 'status': status, 'size': 512,
             'request': {'host': 'provisioning.example.invalid', 'remote_ip': ADDR[0],
                         'method': 'GET', 'uri': path or '/' + MAC + '.cfg'}}
        e.update(extra)
        return json.dumps(e).encode() + b'\n'

    def rows(self):
        with self.m.connect() as c:
            return c.execute('SELECT a.*, h.* FROM audit a JOIN http_requests h ON h.audit_id=a.id ORDER BY a.id').fetchall()

    def test_import_success_error_and_identity_without_reading_configs(self):
        self.log.write_bytes(self.record('/y000000000066.cfg') + self.record(status=404))
        result = self.reader.sync()
        self.assertEqual(result['added'], 2)
        rows = self.rows()
        self.assertEqual([r['status'] for r in rows], [200, 404])
        self.assertEqual(rows[0]['mac'], MAC)
        self.assertEqual(rows[0]['path'], '/y000000000066.cfg')
        self.assertIsNone(rows[0]['profile'])
        self.assertIsNone(rows[0]['attempt'])
        self.assertEqual(self.sent, [])
        self.assertFalse((self.root / (MAC + '.cfg')).exists())

    def test_headers_queries_fragments_and_bodies_not_persisted(self):
        raw = json.loads(self.record('/' + MAC + '.cfg?password=SECRET#TOKEN'))
        raw['request']['headers'] = {'Authorization': ['SECRET'], 'Cookie': ['TOKEN']}
        raw['body'] = 'SECRET-CONFIG-PASSWORD'
        self.log.write_text(json.dumps(raw) + '\n')
        self.reader.sync()
        with self.m.connect() as c:
            dump = '\n'.join(c.iterdump())
        for secret in ('SECRET', 'TOKEN', 'password=', 'Authorization', 'Cookie'):
            self.assertNotIn(secret, dump)
        self.assertEqual(self.rows()[0]['path'], '/' + MAC + '.cfg')

    def test_repeated_refresh_restart_rotation_and_copy_do_not_duplicate(self):
        first = self.record()
        self.log.write_bytes(first)
        self.assertEqual(self.reader.sync()['added'], 1)
        self.assertEqual(AccessLog(self.m, self.logs).sync()['added'], 0)
        self.log.rename(self.logs / 'access-2026-12-11T00-00-00.000.log')
        self.log.write_bytes(self.record(status=403))
        self.assertEqual(self.reader.sync()['added'], 1)
        (self.logs / 'access-2026-12-11T01-00-00.000-size.log').write_bytes(first)
        self.assertEqual(self.reader.sync()['added'], 0)
        self.assertEqual(len(self.rows()), 2)

    def test_truncate_and_partial_append(self):
        raw = self.record()
        self.log.write_bytes(raw[:40])
        self.assertTrue(self.reader.sync()['pending'])
        self.assertEqual(self.rows(), [])
        with self.log.open('ab') as f:
            f.write(raw[40:])
        self.assertEqual(self.reader.sync()['added'], 1)
        self.log.write_bytes(self.record(status=404))
        self.assertEqual(self.reader.sync()['added'], 1)
        self.assertEqual(len(self.rows()), 2)

    def test_oversized_line_cannot_inject_tail_as_record(self):
        injected = self.record(status=403)
        self.log.write_bytes(b'x' * (MAX_LINE * 2) + injected + self.record(status=404))
        with patch('phone_manager.access_log.MAX_LINES', 1):
            for _ in range(5):
                self.reader.sync()
        self.assertEqual([r['status'] for r in self.rows()], [404])

    def test_bounded_batches_finish_without_loss(self):
        self.log.write_bytes(b''.join(self.record() for _ in range(7)))
        with patch('phone_manager.access_log.MAX_LINES', 2):
            self.assertTrue(self.reader.sync()['pending'])
            self.assertEqual(len(self.rows()), 2)
            for _ in range(4):
                self.reader.sync()
        self.assertEqual(len(self.rows()), 7)

    def test_malformed_unrelated_and_unsafe_paths_are_ignored(self):
        records = [b'not JSON\n', b'[]\n']
        for path in ('/../secret.cfg', '/%2e%2e/secret.cfg', '/a%0ab.cfg', '//other/a.cfg', '/secret.pem', '/a%3fb.cfg'):
            records.append(self.record(path))
        records.append(self.record(logger='http.log.access.management'))
        records.append(self.record(ts=float('nan')))
        e = json.loads(self.record())
        e['request']['host'] = 'management.example.invalid'
        records.append(json.dumps(e).encode() + b'\n')
        self.log.write_bytes(b''.join(records) + self.record('/directories/staff.xml'))
        self.reader.sync()
        self.assertEqual([r['path'] for r in self.rows()], ['/directories/staff.xml'])

    def test_no_false_mac_match_for_stale_or_ambiguous_inventory(self):
        with self.m.connect() as c:
            c.execute('UPDATE devices SET seen=?', (time.time() - 1000,))
        self.log.write_bytes(self.record())
        self.reader.sync()
        self.assertIsNone(self.rows()[0]['mac'])
        self.assertEqual(self.rows()[0]['ip'], ADDR[0])

    def test_disabled_missing_permissions_and_symlink_do_not_break_gui(self):
        self.assertEqual(AccessLog(self.m).sync()['state'], 'disabled')
        self.assertEqual(AccessLog(self.m, self.base / 'missing').sync()['state'], 'missing')
        self.assertEqual(self.reader.sync()['state'], 'waiting')
        self.log.symlink_to(self.root / 'staff.cfg')
        self.assertEqual(self.reader.sync()['state'], 'unavailable')
        with patch('phone_manager.access_log.os.scandir', side_effect=PermissionError):
            self.assertEqual(self.reader.sync()['state'], 'permission')
        self.assertEqual(self.rows(), [])

    def test_concurrent_refreshes_import_once(self):
        self.log.write_bytes(b''.join(self.record() for _ in range(20)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.reader.sync(), range(4)))
        self.assertEqual(len(self.rows()), 20)

    def test_http_outcomes_do_not_overclaim(self):
        self.assertEqual(outcome('GET', 200), 'Served by Caddy')
        self.assertIn('Partial', outcome('GET', 206))
        self.assertIn('Headers only', outcome('HEAD', 200))
        self.assertIn('no file body', outcome('GET', 304))
        self.assertIn('not a file download', outcome('GET', 302))
        self.assertEqual(outcome('GET', 404), 'File not found')
        self.assertEqual(outcome('GET', 500), 'HTTP error')


class AccessLogWebTests(test_web.WebTests):
    # Inherit the normal web security tests with the importer enabled.
    def setUp(self):
        self.logdir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.logdir)
        env = patch.dict(os.environ, {'PROVISION_LOG_DIR': str(self.logdir)})
        env.start()
        self.addCleanup(env.stop)
        super().setUp()

    def test_file_requests_are_authenticated_visible_and_filterable(self):
        e = {'logger': LOGGER, 'ts': time.time(), 'status': 404, 'size': 0,
             'request': {'host': 'provisioning.example.invalid', 'remote_ip': ADDR[0],
                         'method': 'GET', 'uri': '/missing.cfg?password=DO-NOT-SHOW'}}
        (self.logdir / 'access.log').write_text(json.dumps(e) + '\n')
        self.get()
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM http_requests').fetchone()[0], 0)
        self.login()
        page = self.get('/?audit=http').get_data(as_text=True)
        audit = page.split('<h2 id="logs">', 1)[1]
        for expected in ('GET /missing.cfg', ADDR[0], '404', 'File not found', 'IP match (unverified)'):
            self.assertIn(expected, audit)
        self.assertNotIn('DO-NOT-SHOW', page)
        self.assertNotIn('<td>login</td>', audit)
        self.assertIn('<td>login</td>', self.get('/?audit=all').get_data(as_text=True))
