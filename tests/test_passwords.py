import contextlib
import io
import unittest
from unittest.mock import patch
from phone_manager import setup_auth
from tools import install


class PasswordPromptTests(unittest.TestCase):
    def test_short_long_and_mismatched_entries_retry_without_echoing(self):
        for module in (install, setup_auth):
            with self.subTest(module=module.__name__):
                output = io.StringIO()
                entries = ['short', 'x' * 257, 'mismatch-one', 'mismatch-two', 'eight-ok', 'eight-ok']
                with patch.object(module.getpass, 'getpass', side_effect=entries) as prompt, contextlib.redirect_stdout(output):
                    self.assertEqual(module.prompt_password(), 'eight-ok')
                self.assertEqual(prompt.call_count, 6)
                self.assertIn('at least 8', output.getvalue())
                self.assertIn('no more than 256', output.getvalue())
                self.assertIn('did not match', output.getvalue())
                for value in entries:
                    self.assertNotIn(value, output.getvalue())

    def test_maximum_length_is_accepted(self):
        for module in (install, setup_auth):
            with self.subTest(module=module.__name__), patch.object(module.getpass, 'getpass', return_value='x' * 256):
                self.assertEqual(module.prompt_password(), 'x' * 256)

    def test_user_can_cancel_prompt(self):
        for module in (install, setup_auth):
            with self.subTest(module=module.__name__), patch.object(module.getpass, 'getpass', side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    module.prompt_password()
