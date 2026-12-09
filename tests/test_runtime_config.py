import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from phone_manager.core import from_env


class RuntimeSettingsTests(unittest.TestCase):
    def test_site_settings_are_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                from_env()

    def test_separate_process_uses_configured_voice_address_and_url(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'config').mkdir()
            (root / 'profiles.json').write_text(json.dumps({'staff': 'staff.cfg'}))
            env = dict(os.environ, DATA_DIR=str(root / 'data'), CONFIG_DIR=str(root / 'config'),
                       PROFILES_FILE=str(root / 'profiles.json'), PROVISION_URL='http://config.example.invalid/',
                       VOICE_IP='198.51.100.5', VOICE_CIDR='198.51.100.0/24')
            code = '''from phone_manager.core import from_env, VOICE_IP, VOICE_NETWORK, URL
from phone_manager.sip import exchange, parse
from tests.test_manager import subscribe, MAC
m=from_env()
assert m.dry_run and not m.writes
assert VOICE_IP=='198.51.100.5' and str(VOICE_NETWORK)=='198.51.100.0/24'
_, h=parse(subscribe())
ok, notify=exchange(MAC,h,('198.51.100.204',5059),'tag','branch')
assert b'198.51.100.5:5060' in notify
assert notify.endswith(b'http://config.example.invalid/')
'''
            subprocess.run([sys.executable, '-c', code], env=env, check=True, capture_output=True)
