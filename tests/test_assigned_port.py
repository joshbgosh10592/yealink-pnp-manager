from unittest.mock import patch
from werkzeug.security import generate_password_hash
from phone_manager.web import create_app
from phone_manager.unifi import PoE
from tests.test_manager import Base, MAC
from tests.test_unifi import SITE, SWITCH
from tests.test_unifi_gui import CatalogAPI


class AssignedPortTests(Base):
    def setUp(self):
        super().setUp()
        self.config = {'origin':'https://unifi.example.test','site_id':'','phones':{}}
        self.api = CatalogAPI()
        self.poe = PoE(self.m, lambda:self.config, lambda _:self.api)

    def test_saved_name_persists_and_home_works_without_unifi(self):
        self.poe.save_mapping(MAC,SITE,SWITCH,7,self.poe.revision(self.config))
        restarted = PoE(self.m, lambda:self.config, lambda _:self.api)
        origin = 'https://phones.example.test'
        app = create_app(self.m, {'username':'admin','password_hash':generate_password_hash('fixture-only',method='pbkdf2:sha256:1000'),'session_key':'a'*96},origin,restarted)
        client = app.test_client()
        with client.session_transaction(base_url=origin) as s:
            s['admin'] = True
        with patch.object(self.api,'request',side_effect=AssertionError('Dashboard must not contact UniFi')):
            page = client.get('/',base_url=origin).get_data(as_text=True)
        self.assertIn('Assigned Port: <strong>Test switch Port 7</strong>',page)
        self.assertFalse(self.api.sent)

    def test_existing_mapping_without_name_and_catalog_refresh(self):
        with self.m.connect() as c:
            c.execute('INSERT INTO poe_mappings VALUES(?,?,?,?,?,?)', (self.config['origin'],MAC,SITE,SWITCH,7,'old'))
        self.assertIsNone(self.poe.assigned_ports()[MAC]['label'])
        self.poe.selection(MAC,SITE)
        self.assertEqual(self.poe.assigned_ports()[MAC]['label'],'Test switch')
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT version FROM poe_mappings').fetchone()[0],'old')

    def test_compose_precedence_and_controller_scoping(self):
        self.assertEqual(self.poe.assigned_ports(),{})
        self.poe.save_mapping(MAC,SITE,SWITCH,7,self.poe.revision(self.config))
        self.config.update(site_id=SITE,phones={MAC:{'device_id':SWITCH,'port':8,'direct_phone_port':True}})
        self.assertEqual(self.poe.assigned_ports()[MAC]['port'],8)
        self.config.update(origin='https://other.example.test',phones={})
        self.assertEqual(self.poe.assigned_ports(),{})
