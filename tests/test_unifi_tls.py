import os
import ssl
import unittest
from unittest.mock import patch
from phone_manager.core import SafeError
from phone_manager.unifi import UniFiAPI, read_config, tls_verification, PoE


class UniFiTLSTests(unittest.TestCase):
    def context(self, flag=None, **extra):
        env = {'UNIFI_API_KEY':'TEST-KEY-ONLY'}
        if flag is not None:
            env['UNIFI_VERIFY_TLS'] = flag
        with patch.dict(os.environ, env, clear=True), patch('phone_manager.unifi.build_opener') as build:
            UniFiAPI(dict(origin='https://unifi.example.test', **extra))
            return next(h._context for h in build.call_args.args if hasattr(h, '_context'))

    def test_explicit_opt_out_is_local_and_still_tls(self):
        context = self.context('false', ca_pem='ignored-when-disabled', ca_file='/not-present')
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_NONE)
        self.assertEqual(context.protocol, ssl.PROTOCOL_TLS_CLIENT)
        for context in (self.context(), self.context('true'), ssl.create_default_context()):
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_invalid_flags_do_not_silently_disable_verification(self):
        for flag in ('', 'False', '0', 'off', 'typo'):
            with self.subTest(flag=flag), self.assertRaises(SafeError):
                self.context(flag)
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(tls_verification({}))
            self.assertFalse(tls_verification({'verify_tls':False}))
            with self.assertRaises(SafeError):
                tls_verification({'verify_tls':'false'})

    def test_config_revision_changes_when_tls_policy_changes(self):
        with patch.dict(os.environ, {'UNIFI_ORIGIN':'https://unifi.example.test','UNIFI_SITE_ID':'','UNIFI_PHONES_JSON':'{}'}, clear=True):
            verified = read_config()
            with patch.dict(os.environ, {'UNIFI_VERIFY_TLS':'false'}):
                unverified = read_config()
        self.assertTrue(verified['verify_tls'])
        self.assertFalse(unverified['verify_tls'])
        self.assertNotEqual(PoE.revision(verified), PoE.revision(unverified))
