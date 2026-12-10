import copy
import errno
import io
import json
import os
import socket
import ssl
from urllib.error import HTTPError, URLError
from unittest.mock import patch, MagicMock
from werkzeug.security import generate_password_hash
from phone_manager.core import SafeError
from phone_manager.unifi import PoE, UniFiAPI, read_config
from phone_manager.web import create_app
from tests.test_manager import Base, MAC, ADDR
from tests.test_unifi import FakeAPI, SITE, SWITCH

OTHER = '00000000-0000-4000-8000-000000000003'


class CatalogAPI(FakeAPI):
    def __init__(self):
        super().__init__()
        self.sites = [{'id':SITE, 'name':'Church'}]

    def request(self, path, body=None):
        if path.startswith('/sites?'):
            return {'data':self.sites, 'totalCount':len(self.sites)}
        if '/devices?' in path:
            return {'data':[{'id':SWITCH,'name':'Test switch','features':['switching']}], 'totalCount':1}
        return super().request(path, body)


class GuiMappingTests(Base):
    def setUp(self):
        super().setUp()
        self.config = {'origin':'https://unifi.example.test','site_id':'','phones':{}}
        self.api = CatalogAPI()
        self.poe = PoE(self.m, lambda:copy.deepcopy(self.config), lambda _:self.api)
        self.revision = self.poe.revision(self.config)

    def save(self, mac=MAC, site=SITE, device=SWITCH, port='7', revision=None):
        self.poe.save_mapping(mac, site, device, port, revision or self.revision)

    def test_discovery_without_site_and_single_site_selection(self):
        page = self.poe.selection(MAC)
        self.assertEqual(page['site'], SITE)
        self.assertEqual(page['switches'][0]['id'], SWITCH)
        page = self.poe.selection(MAC, SITE, SWITCH)
        self.assertEqual(page['ports'][0]['idx'], 7)
        self.assertFalse(self.api.sent)
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM poe_mappings').fetchone()[0], 0)

    def test_multiple_sites_require_selection_and_cross_site_rejected(self):
        self.api.sites.append({'id':OTHER,'name':'Other'})
        self.assertEqual(self.poe.selection(MAC)['site'], '')
        with self.assertRaises(SafeError):
            self.poe.selection(MAC, SWITCH)
        with self.assertRaises(SafeError):
            self.poe.selection(MAC, SITE, OTHER)

    def test_mapping_persists_and_powers_only_on_separate_confirmation(self):
        self.save()
        self.assertFalse(self.api.sent)
        restarted = PoE(self.m, lambda:copy.deepcopy(self.config), lambda _:self.api)
        self.assertEqual(restarted.settings(MAC)['phones'][MAC]['port'],7)
        with patch.dict(os.environ, {'UNIFI_ALLOW_POWER_CYCLE':'true'}):
            aid = restarted.preview(MAC)['id']
            self.assertFalse(self.api.sent)
            restarted.execute(aid)
        self.assertEqual(len(self.api.sent),1)

    def test_mapping_change_invalidates_preview_and_other_controller_has_no_mapping(self):
        self.save()
        aid = self.poe.preview(MAC)['id']
        self.save()
        with self.assertRaises(SafeError):
            self.poe.execute(aid)
        self.config['origin'] = 'https://another.example.test'
        self.assertNotIn(MAC, self.poe.settings(MAC)['phones'])
        self.assertFalse(self.api.sent)

    def test_compose_mapping_is_authoritative_and_not_overwritten(self):
        self.save()
        self.config.update(site_id=SITE, phones={MAC:{'device_id':SWITCH,'port':8,'direct_phone_port':True}})
        self.assertEqual(self.poe.settings(MAC)['phones'][MAC]['port'],8)
        with self.assertRaises(SafeError):
            self.save(revision=self.poe.revision(self.config))

    def test_invalid_unknown_and_stale_selections_make_no_mapping(self):
        for kwargs in ({'site':'../bad'}, {'device':'../bad'}, {'port':'7/actions'}, {'port':'0'},
                       {'mac':'020000000099'}, {'revision':'old'}, {'port':'8'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(SafeError):
                self.save(**kwargs)
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM poe_mappings').fetchone()[0],0)
        self.assertFalse(self.api.sent)

    def test_duplicate_port_for_another_phone_is_blocked(self):
        self.save()
        other_mac = '020000000009'
        with self.m.connect() as c:
            c.execute('INSERT INTO devices(mac,ip,port,seen) VALUES(?,?,?,0)', (other_mac,ADDR[0],5059))
        self.api.client['macAddress'] = '02:00:00:00:00:09'
        with self.assertRaises(SafeError):
            self.save(mac=other_mac)
        self.assertFalse(self.api.sent)

    def test_gui_auth_csrf_confirmation_and_no_secret_rendering(self):
        origin = 'https://phones.example.test'
        app = create_app(self.m, {'username':'admin','password_hash':generate_password_hash('test-password-only',method='pbkdf2:sha256:1000'),'session_key':'a'*96},origin,self.poe)
        client = app.test_client()
        path = '/unifi/'+MAC+'/setup'
        self.assertEqual(client.get(path,base_url=origin).location,'/login')
        client.get('/login',base_url=origin)
        with client.session_transaction(base_url=origin) as session:
            csrf = session['csrf']
        client.post('/login',base_url=origin,headers={'Origin':origin},data={'csrf':csrf,'username':'admin','password':'test-password-only'})
        with client.session_transaction(base_url=origin) as session:
            csrf = session['csrf']
        page = client.get(path+'?site='+SITE+'&device='+SWITCH,base_url=origin)
        self.assertIn('Port 7',page.get_data(as_text=True))
        data = {'site':SITE,'device':SWITCH,'port':'7','revision':self.revision,'confirm':'yes'}
        self.assertEqual(client.post(path,base_url=origin,headers={'Origin':origin},data=data).status_code,403)
        data['csrf'] = csrf
        data['confirm'] = ''
        self.assertEqual(client.post(path,base_url=origin,headers={'Origin':origin},data=data).status_code,400)
        data['confirm'] = 'yes'
        self.assertEqual(client.post(path,base_url=origin,headers={'Origin':origin},data=data).status_code,302)
        self.assertFalse(self.api.sent)
        with patch.object(self.poe, 'selection', side_effect=SafeError('UniFi certificate verification failed.')):
            page = client.get(path,base_url=origin)
            self.assertIn('certificate verification failed',page.get_data(as_text=True))

    def test_blank_site_and_mapping_are_valid_for_discovery(self):
        with patch.dict(os.environ, {'UNIFI_ORIGIN':'https://unifi.example.test','UNIFI_SITE_ID':'','UNIFI_PHONES_JSON':'{}'}):
            self.assertEqual(read_config()['phones'],{})


class DiagnosticTests(Base):
    def api(self):
        with patch.dict(os.environ, {'UNIFI_API_KEY':'PRIVATE-KEY-FIXTURE'}):
            api = UniFiAPI({'origin':'https://unifi.example.test'})
        api.opener = MagicMock()
        return api

    def test_http_errors_are_actionable_without_body_or_key(self):
        for code in (401,403,404,429,500):
            with self.subTest(code=code):
                api = self.api()
                api.opener.open.side_effect = HTTPError('https://secret.example',code,'PRIVATE-KEY-FIXTURE',{},io.BytesIO(b'PRIVATE-RESPONSE'))
                with self.assertRaises(SafeError) as error:
                    api.request('/sites')
                self.assertNotIn('PRIVATE',str(error.exception))
                self.assertNotIn('secret.example',str(error.exception))
                if code != 500:
                    self.assertIn(str(code),str(error.exception))

    def test_tls_dns_refusal_timeout_and_malformed_json(self):
        cases = [(socket.gaierror('PRIVATE'), 'resolved'), (ConnectionRefusedError(errno.ECONNREFUSED,'PRIVATE'),'refused'),
                 (TimeoutError('PRIVATE'),'timed out')]
        for code, expected in ((18,'verification failed'),(62,'does not match'),(64,'does not match'),(10,'expired')):
            e = ssl.SSLCertVerificationError(1,'PRIVATE')
            e.verify_code = code
            cases.append((e,expected))
        for reason, expected in cases:
            with self.subTest(expected=expected):
                api = self.api()
                api.opener.open.side_effect = URLError(reason)
                with self.assertRaises(SafeError) as error:
                    api.request('/sites')
                self.assertIn(expected,str(error.exception))
                self.assertNotIn('PRIVATE',str(error.exception))
        api = self.api()
        response = api.opener.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'PRIVATE-NOT-JSON'
        with self.assertRaises(SafeError) as error:
            api.request('/sites')
        self.assertIn('invalid',str(error.exception))
        self.assertNotIn('PRIVATE',str(error.exception))

    def test_missing_key_and_bad_ca_are_safe_and_specific(self):
        with patch.dict(os.environ, {'UNIFI_API_KEY':''}), self.assertRaises(SafeError) as error:
            UniFiAPI({'origin':'https://unifi.example.test'})
        self.assertIn('empty',str(error.exception))
        with patch.dict(os.environ, {'UNIFI_API_KEY':'PRIVATE'}), self.assertRaises(SafeError) as error:
            UniFiAPI({'origin':'https://unifi.example.test','ca_pem':'PRIVATE-INVALID-PEM'})
        self.assertIn('PEM',str(error.exception))
        self.assertNotIn('PRIVATE',str(error.exception))
