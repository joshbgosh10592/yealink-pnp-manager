import argparse
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from werkzeug.security import check_password_hash
from tools import install as installer
from tools.check_public import findings


def example_site(root):
    return {'storage': str(root / 'private'), 'config_root': str(root / 'config'),
            'provision_url': 'http://provisioning.example.invalid/',
            'voice_ip': '192.0.2.5', 'voice_cidr': '192.0.2.0/24', 'voice_network': 'voice_macvlan',
            'management_network': 'caddy_bridge', 'origin': 'https://phones.example.invalid',
            'admin_cidrs': ['198.51.100.0/24'], 'tls': 'internal', 'profiles': {'staff': 'staff.cfg'},
            'caddy_container': 'caddy', 'caddyfile': str(root / 'Caddyfile')}


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.site = example_site(self.root)
        (self.root / 'config').mkdir()
        (self.root / 'config/staff.cfg').write_text('PRIVATE-PHONE-CONFIG')
        self.digest = 'ghcr.io/example/manager@sha256:' + 'a' * 64

    def test_manifest_passive_and_separated_no_ports(self):
        document = installer.compose(self.site, self.digest)
        web = document['services']['phone-manager']
        listener = document['services']['phone-listener']
        self.assertEqual(set(web['networks']), {'management'})
        self.assertEqual(set(listener['networks']), {'voice'})
        for service in (web, listener):
            self.assertNotIn('ports', service)
            self.assertEqual(service['environment']['DRY_RUN'], 'true')
            self.assertEqual(service['image'], self.digest)
            self.assertTrue(next(v for v in service['volumes'] if v['target'] == '/config')['read_only'])
        self.assertFalse(any(v['target'] == '/secrets' for v in listener['volumes']))

    def test_bad_urls_and_mutable_images_rejected(self):
        for url in ('http://user:pass@example.invalid/', 'http://example.invalid/?secret=yes',
                    'http://example.invalid/\nInjected', 'file:///config/'):
            with self.assertRaises(installer.SetupError):
                installer.validate_url(url)
        for image in ('ghcr.io/example/manager:latest', 'ghcr.io/example/manager:main', 'bad;command'):
            with self.assertRaises(installer.SetupError):
                installer.image_parts(image)
        self.assertEqual(installer.image_parts('ghcr.io/example/manager:v0.2.0')[1], 'v0.2.0')

    def test_url_trailing_slashes_normalized_and_directory_path_preserved(self):
        for url in ('http://example.invalid', 'http://example.invalid/'):
            self.assertEqual(installer.validate_url(url), 'http://example.invalid/')
        for url in ('http://example.invalid/Yealink', 'http://example.invalid/Yealink/'):
            self.assertEqual(installer.validate_url(url), 'http://example.invalid/Yealink/')
        for url in ('https://phones.example.invalid', 'https://phones.example.invalid/'):
            self.assertEqual(installer.validate_url(url, management=True), 'https://phones.example.invalid')
        for url in ('http://phones.example.invalid/', 'https://phones.example.invalid/dashboard',
                    'https://phones.example.invalid/?secret=yes', 'https://user:pass@phones.example.invalid/'):
            with self.assertRaises(installer.SetupError):
                installer.validate_url(url, management=True)

    def test_summary_includes_choices_but_never_private_fields_or_file_contents(self):
        self.site.update(automatic_caddy=True, admin_cidrs=['198.51.100.0/24', '203.0.113.0/24'],
                         password='DO-NOT-PRINT-PASSWORD', session_key='DO-NOT-PRINT-KEY')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            installer.print_summary(self.site, 'ghcr.io/example/manager:v0.2.0', self.root,
                                    'portainer', self.digest, 'prepared')
        text = output.getvalue()
        for key in ('storage', 'config_root', 'provision_url', 'voice_ip', 'voice_cidr', 'voice_network',
                    'management_network', 'origin', 'tls', 'caddy_container', 'caddyfile'):
            self.assertIn(self.site[key], text)
        for value in self.site['admin_cidrs'] + ['staff -> staff.cfg', 'Portainer', self.digest, 'prepared']:
            self.assertIn(value, text)
        for private in ('DO-NOT-PRINT-PASSWORD', 'DO-NOT-PRINT-KEY', 'PRIVATE-PHONE-CONFIG'):
            self.assertNotIn(private, text)

    def test_show_older_settings_is_read_only_and_does_not_require_docker(self):
        path = self.root / 'installation.json'
        installer.save_json(path, {'site': self.site, 'image': 'ghcr.io/example/manager:v0.2.0',
                                  'digest': self.digest, 'owner': 'portainer', 'status': 'prepared'})
        original = path.read_bytes()
        output = io.StringIO()
        with patch.object(installer.sys, 'argv', ['install.py', 'show', '--directory', str(self.root)]), \
                patch.object(installer, 'docker_check') as docker, patch.object(installer, 'run') as run, \
                contextlib.redirect_stdout(output):
            self.assertEqual(installer.main(), 0)
        docker.assert_not_called()
        run.assert_not_called()
        self.assertEqual(path.read_bytes(), original)
        self.assertIn('not recorded by the older installer', output.getvalue())
        self.assertIn(self.site['provision_url'], output.getvalue())

    def test_voice_and_profile_validation(self):
        self.assertEqual(installer.validate_voice('192.0.2.5', '192.0.2.0/24')[0], '192.0.2.5')
        for ip in ('192.0.2.0', '192.0.2.255', '198.51.100.5'):
            with self.assertRaises(installer.SetupError):
                installer.validate_voice(ip, '192.0.2.0/24')
        for target in ('../outside.cfg', '/etc/passwd', 'missing.cfg'):
            with self.assertRaises(installer.SetupError):
                installer.validate_profile(self.root / 'config', target)
        self.assertEqual(installer.validate_profile(self.root / 'config', 'staff.cfg'), 'staff.cfg')

    def test_credentials_private_and_compatible_no_phone_writes(self):
        with patch.object(installer.os, 'chown'), patch.object(installer.getpass, 'getpass', return_value='a-test-password-for-tests'):
            installer.prepare_storage(self.site)
        auth = self.root / 'private/secrets/auth.json'
        creds = json.loads(auth.read_text())
        self.assertTrue(check_password_hash(creds['password_hash'], 'a-test-password-for-tests'))
        self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / 'config/staff.cfg').read_text(), 'PRIVATE-PHONE-CONFIG')
        with self.assertRaises(FileExistsError):
            installer.write_new(auth, 'must not replace')

    def test_caddy_append_preserves_existing_site_and_is_idempotent(self):
        p = self.root / 'Caddyfile'
        original = 'http://provisioning.example.invalid {\n    file_server\n}\n'
        p.write_text(original)
        with patch.object(installer, 'run', return_value='') as run:
            installer.edit_caddy(self.site, self.root)
            installer.edit_caddy(self.site, self.root)
            self.assertEqual(run.call_count, 2)
        self.assertTrue(p.read_text().startswith(original))
        self.assertEqual(p.read_text().count('# BEGIN yealink-pnp-manager'), 1)
        backup = next((self.root / 'backups').iterdir())
        self.assertEqual(backup.read_text(), original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)

    def test_caddy_failed_validation_restores_original(self):
        p = self.root / 'Caddyfile'
        p.write_text('original private config')
        with patch.object(installer, 'run', side_effect=[installer.SetupError('validate failed'), '']):
            with self.assertRaises(installer.SetupError):
                installer.edit_caddy(self.site, self.root)
        self.assertEqual(p.read_text(), 'original private config')

    def test_failed_update_stops_and_preserves_database_snapshot(self):
        data = self.root / 'private/data'
        data.mkdir(parents=True)
        (data / 'inventory.sqlite3').write_text('snapshot fixture')
        record = {'site': self.site, 'owner': 'compose', 'image': 'ghcr.io/example/manager:v0.2.0',
                  'digest': self.digest, 'status': 'started'}
        installer.save_json(self.root / 'installation.json', record)
        installer.save_json(self.root / 'compose.json', installer.compose(self.site, self.digest))
        commands = []
        def run(args, **kwargs):
            commands.append(args)
            if 'up' in args:
                raise installer.SetupError('health check failed')
            return ''
        with patch.object(installer, 'pull_pinned', return_value=self.digest.replace('a'*64, 'b'*64)), patch.object(installer, 'ask', return_value='yes'), patch.object(installer, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(installer.SetupError):
                installer.update(argparse.Namespace(directory=str(self.root), version='v0.2.1'))
        self.assertEqual(json.loads((self.root / 'installation.json').read_text())['status'], 'update_failed')
        self.assertEqual(list((self.root / 'backups').glob('*/data/inventory.sqlite3'))[0].read_text(), 'snapshot fixture')
        self.assertEqual(commands[-1][-1], 'stop')

    def test_publication_check_detects_runtime_files(self):
        (self.root / 'auth.json').write_text('private')
        (self.root / 'ordinary.py').write_text('print("hello")')
        reasons = findings(self.root)
        self.assertTrue(any(path == 'auth.json' for path, reason in reasons))
        self.assertTrue(any(path == 'config/staff.cfg' for path, reason in reasons))
