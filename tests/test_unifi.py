import copy
import json
import os
import time
from unittest.mock import patch
from phone_manager.unifi import PoE, read_config, UniFiAPI, NoRedirect
from phone_manager.core import SafeError
from tests.test_manager import Base, MAC, ADDR
from phone_manager.web import create_app
from werkzeug.security import generate_password_hash

SITE = '00000000-0000-4000-8000-000000000001'
SWITCH = '00000000-0000-4000-8000-000000000002'


class FakeAPI:
    def __init__(self):
        self.sent = []
        self.client = {'type':'WIRED', 'macAddress':'02:00:00:00:00:01', 'ipAddress':ADDR[0], 'uplinkDeviceId':SWITCH}
        self.device = {'id':SWITCH, 'name':'Test switch', 'state':'ONLINE', 'features':{'switching':{}},
                       'interfaces':{'ports':[{'idx':7,'state':'UP','poe':{'enabled':True,'state':'UP'}}]}}
        self.fail = False

    def request(self, path, body=None):
        if body is not None:
            self.sent.append((path, body))
            if self.fail:
                raise OSError('SECRET-KEY-DO-NOT-LOG')
            return None
        return {'totalCount':1, 'data':[self.client]} if '/clients?' in path else self.device


class PoETests(Base):
    def setUp(self):
        super().setUp()
        self.config = {'origin':'https://unifi.example.test', 'site_id':SITE,
                       'phones':{MAC:{'device_id':SWITCH,'port':7,'direct_phone_port':True}}}
        self.api = FakeAPI()
        self.poe = PoE(self.m, lambda: copy.deepcopy(self.config), lambda _: self.api)
        self.env = patch.dict(os.environ, {'UNIFI_ALLOW_POWER_CYCLE':'true'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_confirm_once_and_exact_command(self):
        p = self.poe.preview(MAC)
        self.assertFalse(self.api.sent)
        self.assertIn('accepted', self.poe.execute(p['id']))
        with self.assertRaises(SafeError):
            self.poe.execute(p['id'])
        self.assertEqual(self.api.sent, [('/sites/'+SITE+'/devices/'+SWITCH+'/interfaces/ports/7/actions', {'action':'POWER_CYCLE'})])

    def test_dry_run_and_disabled_write_flag(self):
        for dry, flag in ((True,'true'),(False,'false')):
            with self.subTest(dry=dry), patch.dict(os.environ, {'UNIFI_ALLOW_POWER_CYCLE':flag}):
                self.m.dry_run = dry
                with self.m.connect() as c:
                    c.execute('DELETE FROM poe_actions')
                p = self.poe.preview(MAC)
                self.assertIn('Simulation', self.poe.execute(p['id']))
        self.assertFalse(self.api.sent)

    def test_expiry_supersession_and_cooldown(self):
        p = self.poe.preview(MAC)
        with patch('time.time', return_value=time.time()+121), self.assertRaises(SafeError):
            self.poe.execute(p['id'])
        newer = self.poe.preview(MAC)
        with self.assertRaises(SafeError):
            self.poe.execute(p['id'])
        self.poe.execute(newer['id'])
        with self.assertRaises(SafeError):
            self.poe.execute(self.poe.preview(MAC)['id'])
        self.assertEqual(len(self.api.sent), 1)

    def test_mapping_mode_and_client_changes_block(self):
        changes = [lambda: self.config['phones'][MAC].update(port=8),
                   lambda: setattr(self.m, 'dry_run', True),
                   lambda: self.api.client.update(ipAddress='192.0.2.99'),
                   lambda: self.api.client.update(uplinkDeviceId=SITE)]
        for change in changes:
            with self.subTest(change=change):
                p = self.poe.preview(MAC)
                old = copy.deepcopy(self.config), copy.deepcopy(self.api.client)
                change()
                with self.assertRaises(SafeError):
                    self.poe.execute(p['id'])
                self.config, self.api.client = old
                self.m.dry_run = False
                with self.m.connect() as c:
                    c.execute('DELETE FROM poe_actions')
        self.assertFalse(self.api.sent)

    def test_timeout_is_unknown_never_retried_or_leaked(self):
        p = self.poe.preview(MAC)
        self.api.fail = True
        message = self.poe.execute(p['id'])
        self.assertIn('unknown', message)
        self.assertNotIn('SECRET', message)
        with self.assertRaises(SafeError):
            self.poe.execute(p['id'])
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT state FROM poe_actions').fetchone()[0], 'outcome_unknown')
        self.assertEqual(len(self.api.sent), 1)

    def test_unmapped_wireless_offline_and_nonpoe_rejected(self):
        with self.assertRaises(SafeError):
            self.poe.preview('020000000002')
        for obj, key, value in [(self.api.client,'type','WIRELESS'), (self.api.device,'state','OFFLINE'),
                                (self.api.device['interfaces']['ports'][0]['poe'],'enabled',False)]:
            old = obj[key]
            obj[key] = value
            with self.assertRaises(SafeError):
                self.poe.preview(MAC)
            obj[key] = old
        self.assertFalse(self.api.sent)

    def test_config_requires_https_valid_ids_and_direct_mapping(self):
        path = self.base / 'unifi.json'
        with patch.dict(os.environ, {'UNIFI_CONFIG_FILE':str(path)}):
            self.assertIsNone(read_config())
            for config in (self.config, dict(self.config, origin='http://unifi.example.test'),
                           dict(self.config, site_id='../bad'), dict(self.config, phones={MAC:{'port':7,'device_id':SWITCH}})):
                path.write_text(json.dumps(config))
                if config == self.config:
                    self.assertEqual(read_config()['site_id'], SITE)
                else:
                    with self.assertRaises(SafeError):
                        read_config()

    def test_redirect_never_forwards_key(self):
        with self.assertRaises(SafeError):
            NoRedirect().redirect_request(None,None,302,'',{},'https://evil.example')

    def test_authenticated_web_confirmation_and_csrf(self):
        app = create_app(self.m, {'username':'admin','password_hash':generate_password_hash('test-password-only', method='pbkdf2:sha256:1000'),'session_key':'a'*96}, 'https://phones.example.test', self.poe)
        client = app.test_client()
        origin = 'https://phones.example.test'
        def post(path, data):
            return client.post(path, data=data, base_url=origin, headers={'Origin':origin})
        client.get('/login', base_url=origin)
        with client.session_transaction(base_url=origin) as s:
            token = s['csrf']
        self.assertEqual(post('/unifi/'+MAC+'/preview', {'csrf':token}).status_code,302)
        post('/login', {'csrf':token,'username':'admin','password':'test-password-only'})
        with client.session_transaction(base_url=origin) as s:
            token = s['csrf']
        page = post('/unifi/'+MAC+'/preview', {'csrf':token})
        self.assertIn('Test switch', page.get_data(as_text=True))
        with self.m.connect() as c:
            aid = c.execute('SELECT id FROM poe_actions').fetchone()[0]
        self.assertEqual(post('/unifi/confirm', {'preview':aid,'confirm':'yes'}).status_code,403)
        post('/unifi/confirm', {'csrf':token,'preview':aid})
        self.assertFalse(self.api.sent)
        post('/unifi/confirm', {'csrf':token,'preview':aid,'confirm':'yes'})
        self.assertEqual(len(self.api.sent),1)

    def test_concurrent_confirm_sends_only_once(self):
        import concurrent.futures
        p = self.poe.preview(MAC)
        def run():
            try:
                return self.poe.execute(p['id'])
            except SafeError:
                return 'blocked'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
        self.assertEqual(results.count('blocked'),1)
        self.assertEqual(len(self.api.sent),1)

    def test_claim_survives_service_recreation(self):
        p = self.poe.preview(MAC)
        with self.m.connect() as c:
            c.execute("UPDATE poe_actions SET state='claimed' WHERE id=?", (p['id'],))
        restarted = PoE(self.m, lambda:self.config, lambda _:self.api)
        with self.assertRaises(SafeError):
            restarted.execute(p['id'])
        self.assertFalse(self.api.sent)

    def test_transport_verifies_tls_and_suppresses_errors(self):
        from unittest.mock import MagicMock
        import ssl
        key = self.base / 'key'
        key.write_text('PRIVATE-TEST-API-KEY')
        config = dict(self.config, api_key_file=str(key))
        with patch('phone_manager.unifi.build_opener') as build:
            api = UniFiAPI(config)
            handlers = build.call_args.args
            https = next(h for h in handlers if hasattr(h, '_context'))
            self.assertTrue(https._context.check_hostname)
            self.assertEqual(https._context.verify_mode, ssl.CERT_REQUIRED)
            response = MagicMock()
            response.status = 200
            response.read.return_value = b'{"data":[]}'
            api.opener.open.return_value.__enter__.return_value = response
            self.assertEqual(api.request('/sites'), {'data':[]})
            req = api.opener.open.call_args.args[0]
            self.assertEqual(req.get_header('X-api-key'), 'PRIVATE-TEST-API-KEY')
            api.opener.open.side_effect = OSError('PRIVATE-TEST-API-KEY')
            with self.assertRaises(SafeError) as e:
                api.request('/sites')
            self.assertNotIn('PRIVATE-TEST-API-KEY', str(e.exception))

    def test_inventory_helper_handles_pagination(self):
        from phone_manager.unifi_inventory import inventory
        from unittest.mock import Mock
        api = Mock()
        api.request.side_effect = [{'data':[{'id':SITE,'name':'Test'}], 'totalCount':2},
                                   {'data':[{'id':SWITCH,'name':'Second'}], 'totalCount':2}]
        self.assertEqual(len(inventory(api)), 2)
        self.assertIn('offset=1', api.request.call_args.args[0])
