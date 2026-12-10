import errno
import os
from pathlib import Path
from unittest.mock import patch
from phone_manager.core import SafeError
from tests.test_manager import Base, MAC


class AssignmentTests(Base):
    def change(self, profile):
        with self.m.connect() as c:
            old = c.execute('SELECT profile FROM devices WHERE mac=?',(MAC,)).fetchone()[0]
        return self.m.change_assignment(MAC, profile, self.m.link_state(MAC), old)

    def profile(self):
        with self.m.connect() as c:
            return c.execute('SELECT profile FROM devices WHERE mac=?',(MAC,)).fetchone()[0]

    def test_assign_replace_and_none_preserve_model_and_profile_files(self):
        model = self.root / 'y000000000066.cfg'
        model.symlink_to('staff.cfg')
        self.assertEqual(self.change('staff'),'applied')
        self.assertEqual(os.readlink(self.root / (MAC+'.cfg')),'staff.cfg')
        self.change('common-area')
        self.assertEqual(self.profile(),'common-area')
        self.assertEqual(os.readlink(self.root / (MAC+'.cfg')),'common.cfg')
        self.assertEqual(self.change(None),'cleared')
        self.assertIsNone(self.profile())
        self.assertFalse(os.path.lexists(self.root / (MAC+'.cfg')))
        self.assertEqual(os.readlink(model),'staff.cfg')
        self.assertEqual((self.root/'staff.cfg').read_text(),'SECRET-CONFIG-PASSWORD')
        self.assertEqual((self.root/'common.cfg').read_text(),'PRIVATE-COMMON')
        self.assertEqual(self.change(None),'cleared')

    def test_existing_correct_link_needs_no_filesystem_write(self):
        self.ready()
        with patch('phone_manager.core.os.symlink', side_effect=AssertionError('unnecessary write')), patch('phone_manager.core.os.replace', side_effect=AssertionError('unnecessary rename')):
            self.assertEqual(self.change('staff'),'applied')

    def test_write_failure_keeps_previous_assignment_and_link(self):
        self.ready()
        for code, text in ((errno.EACCES,'permissions'),(errno.EROFS,'read-only'),(errno.ENOSPC,'storage is full')):
            with self.subTest(code=code), patch('phone_manager.core.os.symlink', side_effect=OSError(code,'PRIVATE-DETAIL')):
                with self.assertRaises(SafeError) as e:
                    self.change('common-area')
                self.assertIn(text,str(e.exception))
                self.assertNotIn('PRIVATE',str(e.exception))
            self.assertEqual(self.profile(),'staff')
            self.assertEqual(os.readlink(self.root/(MAC+'.cfg')),'staff.cfg')
        with self.m.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM audit WHERE event='assignment_write_failed'").fetchone()[0],3)

    def test_removal_failure_keeps_assignment(self):
        self.ready()
        with patch.object(Path,'unlink',side_effect=PermissionError(errno.EACCES,'PRIVATE')):
            with self.assertRaises(SafeError):
                self.change(None)
        self.assertEqual(self.profile(),'staff')
        self.assertTrue((self.root/(MAC+'.cfg')).is_symlink())

    def test_none_never_removes_regular_external_broken_or_paused_files(self):
        self.m.assign(MAC,'staff')
        dest = self.root/(MAC+'.cfg')
        dest.write_text('PRIVATE')
        with self.assertRaises(SafeError):
            self.m.change_assignment(MAC,None,'absent','staff')
        self.assertEqual(dest.read_text(),'PRIVATE')
        dest.unlink()
        for target in ('missing.cfg','/etc/passwd'):
            dest.symlink_to(target)
            with self.assertRaises(SafeError):
                self.m.change_assignment(MAC,None,target,'staff')
            self.assertTrue(dest.is_symlink())
            dest.unlink()
        pause = self.root/(MAC+'.cfg.pause')
        pause.symlink_to('staff.cfg')
        with self.assertRaises(SafeError):
            self.m.change_assignment(MAC,None,'absent','staff')
        self.assertTrue(pause.is_symlink())

    def test_dry_run_and_writes_disabled_preserve_both_states(self):
        self.ready()
        for dry,writes in ((True,True),(False,False)):
            self.m.dry_run,self.m.writes = dry,writes
            for profile in ('common-area',None):
                self.assertEqual(self.change(profile),'simulated')
                self.assertEqual(self.profile(),'staff')
                self.assertEqual(os.readlink(self.root/(MAC+'.cfg')),'staff.cfg')

    def test_active_attempt_and_stale_page_block_changes(self):
        self.ready()
        with self.assertRaises(SafeError):
            self.m.change_assignment(MAC,'common-area','absent','staff')
        with self.assertRaises(SafeError):
            self.m.change_assignment(MAC,'common-area','staff.cfg',None)
        self.arm()
        for profile in ('common-area',None):
            with self.assertRaises(SafeError):
                self.change(profile)
        self.assertEqual(self.profile(),'staff')

    def test_rename_failure_cleans_temporary_link_without_changing_inventory(self):
        self.ready()
        with patch('phone_manager.core.os.replace',side_effect=PermissionError(errno.EACCES,'PRIVATE')):
            with self.assertRaises(SafeError):
                self.change('common-area')
        self.assertEqual(list(self.root.glob('.phone-manager-*')),[])
        self.assertEqual(self.profile(),'staff')
        self.assertEqual(os.readlink(self.root/(MAC+'.cfg')),'staff.cfg')
