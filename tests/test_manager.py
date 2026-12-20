import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from phone_manager.core import Manager, SafeError, URL
from phone_manager.sip import Listener, discovery, parse, packet

MAC = '020000000001'
ADDR = ('192.0.2.204', 5059)


def subscribe(mac=MAC):
    return packet([f'SUBSCRIBE sip:MAC{mac}@224.0.1.75 SIP/2.0',
                   'Via: SIP/2.0/UDP 192.0.2.204:5059;branch=z9hG4bKphone',
                   'From: <sip:phone@192.0.2.204>;tag=phone123',
                   f'To: <sip:MAC{mac}@224.0.1.75>', 'Call-ID: test-call',
                   'CSeq: 1 SUBSCRIBE', 'Contact: <sip:192.0.2.204:5059>',
                   'Event: ua-profile', 'User-Agent: Yealink SIP-T46S 66.86.5.1',
                   'Content-Length: 0'])


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'config'
        self.root.mkdir()
        (self.root / 'staff.cfg').write_text('SECRET-CONFIG-PASSWORD')
        (self.root / 'common.cfg').write_text('PRIVATE-COMMON')
        self.profiles = self.base / 'profiles.json'
        self.profiles.write_text(json.dumps({'staff': 'staff.cfg', 'common-area': 'common.cfg'}))
        self.m = Manager(self.base / 'data', self.root, self.profiles, dry_run=False, writes=True)
        self.sent = []
        self.listener = Listener(self.m, lambda data, addr: self.sent.append((data, addr)), lambda _: None)
        self.m.startup()
        self.m.heartbeat()
        self.listener.handle(subscribe(), ADDR)

    def ready(self):
        self.m.assign(MAC, 'staff')
        self.m.apply(MAC, 'absent')

    def arm(self):
        return self.m.arm(MAC, ADDR[0], 180)

    def state(self, aid):
        with self.m.connect() as c:
            return c.execute('SELECT state FROM attempts WHERE id=?', (aid,)).fetchone()[0]

    def reply(self, **overrides):
        _, h = parse(self.sent[-1][0])
        h.update(overrides)
        return packet(['SIP/2.0 200 OK'] + [k + ': ' + h[k] for k in ('via','from','to','call-id','cseq')])


class SafetyTests(Base):
    def test_passive_discovery_stores_only_known_metadata(self):
        self.assertEqual(self.sent, [])
        with self.m.connect() as c:
            d = c.execute('SELECT * FROM devices').fetchone()
            self.assertEqual((d['mac'], d['model'], d['firmware']), (MAC, 'T46S', '66.86.5.1'))

    def test_dry_run_has_no_packets_or_symlink_writes(self):
        self.m.dry_run = True
        self.m.heartbeat()
        self.m.assign(MAC, 'staff')
        self.m.apply(MAC, 'absent')
        self.assertFalse((self.root / (MAC + '.cfg')).exists())
        (self.root / (MAC + '.cfg')).symlink_to('staff.cfg')
        aid = self.arm()
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'dry_run')
        self.assertEqual(self.sent, [])

    def test_tested_exchange_and_duplicate_no_replay(self):
        self.ready()
        aid = self.arm()
        for _ in range(3):
            self.listener.handle(subscribe(), ADDR)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.state(aid), 'notify_sent')
        ok, notify = [p[0] for p in self.sent]
        self.assertTrue(ok.startswith(b'SIP/2.0 200 OK\r\n'))
        self.assertIn(b'CSeq: 2 NOTIFY\r\n', notify)
        self.assertIn(b'Content-Type: application/url\r\n', notify)
        self.assertTrue(notify.endswith(URL.encode()))
        self.assertEqual(self.sent[-1][1], ADDR)
        self.listener.handle(self.reply(), ADDR)
        self.assertEqual(self.state(aid), 'sip_acknowledged')

    def test_hour_window_is_single_use_after_long_wait(self):
        self.ready()
        now = time.time()
        with patch('time.time', return_value=now):
            aid = self.m.arm(MAC, ADDR[0], 3600)
        with self.m.connect() as c:
            row = c.execute('SELECT created,expires FROM attempts WHERE id=?', (aid,)).fetchone()
            self.assertEqual(row['expires'] - row['created'], 3600)
        with patch('time.time', return_value=now + 3500):
            self.listener.handle(subscribe(), ADDR)
            self.listener.handle(subscribe(), ADDR)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.state(aid), 'notify_sent')

    def test_hour_window_expires_without_reply(self):
        self.ready()
        now = time.time()
        with patch('time.time', return_value=now):
            aid = self.m.arm(MAC, ADDR[0], 3600)
        with patch('time.time', return_value=now + 3601):
            self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'expired')
        self.assertFalse(self.sent)

    def test_supported_windows_and_rejection_of_unbounded_values(self):
        self.ready()
        for ttl in (60, 180, 300, 900, 1800, 3600):
            aid = self.m.arm(MAC, ADDR[0], ttl)
            self.m.cancel(aid)
        for ttl in (0, -1, 3601, 86400):
            with self.assertRaises(SafeError):
                self.m.arm(MAC, ADDR[0], ttl)

    def test_ack_must_match_full_transaction(self):
        self.ready()
        aid = self.arm()
        self.listener.handle(subscribe(), ADDR)
        for change in ({'call-id':'other'}, {'cseq':'1 SUBSCRIBE'}, {'via':'wrong'}, {'from':'bad'}, {'to':'bad'}):
            self.listener.handle(self.reply(**change), ADDR)
            self.assertEqual(self.state(aid), 'notify_sent')
        self.listener.handle(self.reply(), (ADDR[0], 5060))
        self.assertEqual(self.state(aid), 'notify_sent')

    def test_wrong_ip_or_mac_never_consumes_arm(self):
        self.ready()
        aid = self.arm()
        self.listener.handle(subscribe(), ('192.0.2.203', 5059))
        self.listener.handle(subscribe('001122334455'), ADDR)
        self.assertEqual(self.state(aid), 'armed')
        self.assertFalse(self.sent)

    def test_expiry_cancel_and_restart(self):
        self.ready()
        aid = self.arm()
        with self.m.connect() as c:
            c.execute('UPDATE attempts SET expires=0 WHERE id=?', (aid,))
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'expired')
        aid = self.arm()
        self.m.cancel(aid)
        self.assertEqual(self.state(aid), 'cancelled')
        aid = self.arm()
        self.m.startup()
        self.assertEqual(self.state(aid), 'interrupted')
        self.listener.handle(subscribe(), ADDR)
        self.assertFalse(self.sent)

    def test_timeout_late_ack_and_rejection(self):
        self.ready()
        aid = self.arm()
        self.listener.handle(subscribe(), ADDR)
        with self.m.connect() as c:
            c.execute('UPDATE attempts SET ack_deadline=0 WHERE id=?', (aid,))
        self.listener.handle(self.reply(), ADDR)
        self.assertEqual(self.state(aid), 'ack_timeout')
        aid = self.arm()
        self.listener.handle(subscribe(), ADDR)
        self.listener.handle(self.reply().replace(b'200 OK', b'403 Forbidden'), ADDR)
        self.assertEqual(self.state(aid), 'sip_rejected')

    def test_send_failure_is_consumed(self):
        self.ready()
        aid = self.arm()
        def failed(*args):
            raise OSError('secret error details')
        self.listener.send = failed
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'send_failed')
        self.listener.handle(subscribe(), ADDR)
        self.assertFalse(self.sent)

    def test_concurrent_discovery_sends_once(self):
        self.ready()
        aid = self.arm()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.listener.handle(subscribe(), ADDR), range(8)))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.state(aid), 'notify_sent')

    def test_symlink_guardrails_and_model_preservation(self):
        model = self.root / 'y000000000066.cfg'
        model.symlink_to('staff.cfg')
        self.ready()
        original = os.readlink(model)
        self.m.assign(MAC, 'common-area')
        with self.assertRaises(SafeError):
            self.m.apply(MAC, 'absent')
        self.m.apply(MAC, 'staff.cfg')
        self.assertEqual(os.readlink(model), original)
        self.assertEqual((self.root / 'staff.cfg').read_text(), 'SECRET-CONFIG-PASSWORD')
        self.assertEqual(os.readlink(self.root / (MAC + '.cfg')), 'common.cfg')

    def test_refuse_regular_broken_external_unapproved_paused(self):
        self.m.assign(MAC, 'staff')
        dest = self.root / (MAC + '.cfg')
        dest.write_text('do not overwrite')
        with self.assertRaises(SafeError):
            self.m.apply(MAC, 'absent')
        self.assertEqual(dest.read_text(), 'do not overwrite')
        dest.unlink()
        for target in ('missing.cfg', '/etc/passwd', 'unapproved.cfg'):
            (self.root / 'unapproved.cfg').touch(exist_ok=True)
            dest.symlink_to(target)
            with self.assertRaises(SafeError):
                self.m.link_state(MAC)
            dest.unlink()
        Path(str(dest) + '.pause').symlink_to('staff.cfg')
        with self.assertRaises(SafeError):
            self.m.apply(MAC, 'absent')
        with self.assertRaises(SafeError):
            self.m.link_state('../escape')

    def test_config_changed_and_profile_assignment_blocked_while_armed(self):
        self.ready()
        aid = self.arm()
        with self.assertRaises(SafeError):
            self.m.assign(MAC, 'common-area')
        with self.assertRaises(SafeError):
            self.arm()
        dest = self.root / (MAC + '.cfg')
        dest.unlink()
        dest.symlink_to('common.cfg')
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'blocked_config_changed')
        self.assertFalse(self.sent)

    def test_old_discovery_allows_arm_but_stale_listener_fails_closed(self):
        self.ready()
        with self.m.connect() as c:
            c.execute('UPDATE health SET beat=0')
        with self.assertRaises(SafeError):
            self.arm()
        self.m.heartbeat()
        with self.m.connect() as c:
            c.execute('UPDATE devices SET seen=0')
        self.assertEqual(self.state(self.arm()), 'armed')

    def test_changed_reviewed_profile_refused(self):
        self.ready()
        with self.assertRaises(SafeError):
            self.m.apply(MAC, 'staff.cfg', 'common-area')
        with self.assertRaises(SafeError):
            self.m.arm(MAC, ADDR[0], 180, 'common-area')

    def test_mode_change_consumes_without_sending(self):
        self.ready()
        aid = self.arm()
        self.m.dry_run = True
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'blocked_mode_changed')
        self.assertFalse(self.sent)

    def test_restart_after_claim_never_replays(self):
        self.ready()
        aid = self.arm()
        with self.m.connect() as c:
            c.execute("UPDATE attempts SET state='claimed' WHERE id=?", (aid,))
        self.m.startup()
        self.listener.handle(subscribe(), ADDR)
        self.assertEqual(self.state(aid), 'interrupted')
        self.assertFalse(self.sent)

    def test_profile_escape_rejected(self):
        outside = self.base / 'outside.cfg'
        outside.write_text('secret')
        (self.root / 'escape.cfg').symlink_to(outside)
        self.m.profiles['escape'] = 'escape.cfg'
        with self.assertRaises(SafeError):
            self.m.target('escape')
        self.profiles.write_text('{"escape":"../outside.cfg"}')
        with self.assertRaises(ValueError):
            Manager(self.base / 'data2', self.root, self.profiles)

    def test_parser_rejects_malformed_and_oversized(self):
        for data in (b'\xff', b'x'*8193, subscribe().replace(b'Call-ID:', b'Via:'),
                     subscribe().replace(b'test-call', b'test\nInjected: header'),
                     subscribe().replace(b'1 SUBSCRIBE', b'1 INVITE')):
            self.assertIsNone(discovery(data, ADDR))
        self.assertIsNone(discovery(subscribe(), ('198.51.100.1', 5059)))


if __name__ == '__main__':
    unittest.main()
