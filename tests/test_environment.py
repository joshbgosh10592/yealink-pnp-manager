import json
import os
import ssl
import unittest
from pathlib import Path
from unittest.mock import patch
from werkzeug.security import check_password_hash
from phone_manager.environment import credentials
from phone_manager.core import Manager, from_env
from phone_manager.unifi import UniFiAPI, read_config
from tests.test_manager import Base
from tests.test_unifi import SITE, SWITCH


class EnvironmentTests(Base):
    def test_first_start_redeploy_and_password_change(self):
        with patch.dict(os.environ, {'ADMIN_USERNAME':'operator','ADMIN_PASSWORD':'test-password-only'}):
            first = credentials(self.m)
            self.assertTrue(check_password_hash(first['password_hash'], 'test-password-only'))
            self.assertEqual(first, credentials(self.m))
            path = self.m.data / 'web-auth.json'
            self.assertNotIn('test-password-only', path.read_text())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with patch.dict(os.environ, {'ADMIN_PASSWORD':'a-different-password'}):
                changed = credentials(self.m)
                self.assertNotEqual(first['session_key'], changed['session_key'])
                self.assertTrue(check_password_hash(changed['password_hash'], 'a-different-password'))
            with self.m.connect() as c:
                self.assertEqual(c.execute('SELECT COUNT(*) FROM devices').fetchone()[0], 1)

    def test_invalid_password_and_profile_errors_do_not_echo_values(self):
        for password in ('', 'short', 'CHANGE-ME-BEFORE-DEPLOYING'):
            with patch.dict(os.environ, {'ADMIN_PASSWORD':password}), self.assertRaises(ValueError):
                credentials(self.m)
        from phone_manager.environment import json_setting
        with patch.dict(os.environ, {'PROFILES_JSON':'PRIVATE-INVALID-INPUT'}):
            with self.assertRaises(ValueError) as e:
                json_setting('PROFILES_JSON')
            self.assertNotIn('PRIVATE-INVALID-INPUT', str(e.exception))

    def test_legacy_credentials_still_work(self):
        path = self.base / 'old-auth.json'
        path.write_text(json.dumps({'username':'existing'}))
        with patch.dict(os.environ, {'AUTH_FILE':str(path)}, clear=True):
            self.assertEqual(credentials(self.m), {'username':'existing'})

    def test_profiles_from_compose_override_file(self):
        env = {'PROVISION_URL':'http://provisioning.example.invalid/', 'VOICE_IP':'192.0.2.5',
               'VOICE_CIDR':'192.0.2.0/24','PROFILES_JSON':'{"staff":"staff.cfg"}',
               'PROFILES_FILE':'/not-present', 'DATA_DIR':str(self.m.data), 'CONFIG_DIR':str(self.root)}
        with patch.dict(os.environ, env, clear=True):
            manager = from_env()
            self.assertEqual(manager.profiles, {'staff':'staff.cfg'})
            self.assertTrue(manager.dry_run)
            self.assertFalse(manager.writes)

    def test_unifi_environment_and_disable_override_file(self):
        env = {'UNIFI_ORIGIN':'https://unifi.example.test', 'UNIFI_SITE_ID':SITE,
               'UNIFI_PHONES_JSON':json.dumps({'020000000001':{'device_id':SWITCH,'port':7,'direct_phone_port':True}}),
               'UNIFI_CA_PEM':'example-ca'}
        with patch.dict(os.environ, env):
            c = read_config()
            self.assertEqual(c['phones']['020000000001']['port'],7)
            self.assertEqual(c['ca_pem'],'example-ca')
            with patch.dict(os.environ, {'UNIFI_ORIGIN':''}):
                self.assertIsNone(read_config())

    def test_unifi_key_and_ca_from_environment(self):
        with patch.dict(os.environ, {'UNIFI_API_KEY':'COMPOSE-TEST-KEY'}), patch('phone_manager.unifi.ssl.create_default_context') as context:
            api = UniFiAPI({'origin':'https://unifi.example.test','ca_pem':'TEST-CA'})
            self.assertEqual(api.key,'COMPOSE-TEST-KEY')
            context.return_value.load_verify_locations.assert_called_once_with(cadata='TEST-CA')
