import contextlib
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid
import ipaddress
from urllib.parse import urlsplit

URL = os.environ.get('PROVISION_URL', 'http://provisioning.example.invalid/')
VOICE_IP = os.environ.get('VOICE_IP', '192.0.2.5')
VOICE_NETWORK = ipaddress.ip_network(os.environ.get('VOICE_CIDR', '192.0.2.0/24'))
GROUP = '224.0.1.75'
MAC = re.compile(r'^[0-9a-f]{12}$')
ACTIVE = ('armed', 'claimed', 'notify_sent')
ARM_WINDOWS = ((60, '1 minute'), (180, '3 minutes'), (300, '5 minutes'),
               (900, '15 minutes'), (1800, '30 minutes'), (3600, '1 hour'))


class SafeError(Exception):
    """Only fixed, non-sensitive messages may be passed to this exception."""


class DiscoveryError(SafeError):
    def __init__(self, audit_code, message):
        super().__init__(message)
        self.audit_code = audit_code


class Manager:
    def __init__(self, data, root, profiles, dry_run=True, writes=False):
        self.data, self.root = Path(data), Path(root).resolve(strict=True)
        self.data.mkdir(parents=True, exist_ok=True)
        self.db = self.data / 'inventory.sqlite3'
        self.dry_run, self.writes = dry_run, writes
        self.profiles = profiles if isinstance(profiles, dict) else json.loads(Path(profiles).read_text())
        if not isinstance(self.profiles, dict) or not self.profiles:
            raise ValueError('Profiles must be a nonempty object')
        for name, path in self.profiles.items():
            if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', name):
                raise ValueError('Invalid profile identifier')
            if not isinstance(path, str) or Path(path).is_absolute() or '..' in Path(path).parts:
                raise ValueError('Profile paths must be confined relative paths')
        with self.connect() as c:
            c.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS phone_labels(
                  mac TEXT PRIMARY KEY, name TEXT, extension TEXT, unifi_name TEXT);
                CREATE TABLE IF NOT EXISTS devices (
                  mac TEXT PRIMARY KEY, ip TEXT NOT NULL, port INTEGER NOT NULL,
                  model TEXT, firmware TEXT, seen REAL NOT NULL, profile TEXT);
                CREATE TABLE IF NOT EXISTS attempts (
                  id TEXT PRIMARY KEY, mac TEXT NOT NULL, ip TEXT NOT NULL,
                  profile TEXT NOT NULL, target TEXT NOT NULL,
                  state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
                  call_id TEXT, branch TEXT, local_tag TEXT, remote_from TEXT,
                  port INTEGER, ack_deadline REAL, mode TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active ON attempts(mac)
                  WHERE state IN ('armed','claimed','notify_sent');
                CREATE TABLE IF NOT EXISTS audit (
                  id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL,
                  event TEXT NOT NULL, mac TEXT, attempt TEXT, profile TEXT);
                CREATE TABLE IF NOT EXISTS health (id INTEGER PRIMARY KEY, beat REAL, mode TEXT);
            ''')

    def connect(self):
        c = sqlite3.connect(self.db, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA busy_timeout=10000')
        return ClosingDB(c)

    @contextlib.contextmanager
    def lock(self):
        with open(self.data / 'operation.lock', 'a') as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def event(self, c, actor, event, mac=None, attempt=None, profile=None):
        c.execute('INSERT INTO audit(at,actor,event,mac,attempt,profile) VALUES(?,?,?,?,?,?)',
                  (time.time(), actor, event, mac, attempt, profile))

    def transition(self, c, row, state, actor='listener'):
        c.execute('UPDATE attempts SET state=? WHERE id=?', (state, row['id']))
        self.event(c, actor, state, row['mac'], row['id'], row['profile'])

    def target(self, profile):
        if profile not in self.profiles:
            raise SafeError('Unknown profile.')
        try:
            p = (self.root / self.profiles[profile]).resolve(strict=True)
            p.relative_to(self.root)
            if not p.is_file() or p.suffix != '.cfg':
                raise ValueError()
            return p
        except (OSError, ValueError, RuntimeError):
            raise SafeError('Profile target is missing or outside the configuration directory.') from None

    def link_state(self, mac):
        if not MAC.fullmatch(mac):
            raise SafeError('Invalid device identifier.')
        p = self.root / (mac + '.cfg')
        if os.path.lexists(str(p) + '.pause'):
            raise SafeError('A paused configuration exists. Resolve it manually first.')
        if not os.path.lexists(p):
            return 'absent'
        if not p.is_symlink():
            raise SafeError('Existing device configuration is not a symlink; refusing to replace it.')
        try:
            resolved = p.resolve(strict=True)
            resolved.relative_to(self.root)
            allowed = []
            for profile in self.profiles:
                try:
                    allowed.append(self.target(profile))
                except SafeError:
                    pass
            if resolved not in allowed:
                raise ValueError()
        except (OSError, ValueError, RuntimeError):
            raise SafeError('Existing symlink is broken, external, or not an approved profile.') from None
        return os.readlink(p)

    def assign(self, mac, profile):
        self.target(profile)
        with self.lock(), self.connect() as c:
            if c.execute("SELECT 1 FROM attempts WHERE mac=? AND state IN ('armed','claimed','notify_sent')", (mac,)).fetchone():
                raise SafeError('Cancel or finish the active attempt before changing profiles.')
            if c.execute('UPDATE devices SET profile=? WHERE mac=?', (profile, mac)).rowcount != 1:
                raise SafeError('Device has not been discovered.')
            self.event(c, 'admin', 'profile_assigned', mac, profile=profile)

    def apply(self, mac, expected, expected_profile=None):
        with self.lock(), self.connect() as c:
            d = c.execute('SELECT * FROM devices WHERE mac=?', (mac,)).fetchone()
            if not d or not d['profile']:
                raise SafeError('Assign a profile first.')
            if expected_profile is not None and d['profile'] != expected_profile:
                raise SafeError('Profile changed since review. Refresh before applying.')
            if c.execute("SELECT 1 FROM attempts WHERE mac=? AND state IN ('armed','claimed','notify_sent')", (mac,)).fetchone():
                raise SafeError('Cancel or finish the active attempt first.')
            target = self.target(d['profile'])
            current = self.link_state(mac)
            if current != expected:
                raise SafeError('Symlink changed since preview. Refresh and review again.')
            if self.dry_run or not self.writes:
                self.event(c, 'admin', 'symlink_dry_run', mac, profile=d['profile'])
                return
            self.event(c, 'admin', 'symlink_change_requested', mac, profile=d['profile'])
            c.commit()  # retain intent even if filesystem mutation or final commit fails
            destination = self.root / (mac + '.cfg')
            temp = self.root / ('.phone-manager-' + uuid.uuid4().hex)
            try:
                os.symlink(os.path.relpath(target, self.root), temp)
                if self.link_state(mac) != expected:
                    raise SafeError('Symlink changed during update.')
                os.replace(temp, destination)
            finally:
                if temp.is_symlink():
                    temp.unlink()
            self.event(c, 'admin', 'symlink_applied', mac, profile=d['profile'])

    def change_assignment(self, mac, profile, expected_link, expected_profile):
        """One confirmed action; update inventory only after the link succeeds."""
        with self.lock(), self.connect() as c:
            self.expire(c)
            d = c.execute('SELECT * FROM devices WHERE mac=?', (mac,)).fetchone()
            if not d:
                raise SafeError('Device has not been discovered.')
            if d['profile'] != expected_profile or self.link_state(mac) != expected_link:
                raise SafeError('Assignment or symlink changed. Refresh and confirm again.')
            if c.execute("SELECT 1 FROM attempts WHERE mac=? AND state IN ('armed','claimed','notify_sent')", (mac,)).fetchone():
                raise SafeError('Cancel or finish the active provisioning attempt before changing the assignment.')
            target = self.target(profile) if profile is not None else None
            if self.dry_run or not self.writes:
                self.event(c, 'admin', 'assignment_dry_run', mac, profile=profile)
                return 'simulated'
            destination = self.root / (mac + '.cfg')
            unchanged = (expected_link == 'absent' if target is None else
                         expected_link != 'absent' and (self.root / expected_link).resolve() == target)
            self.event(c, 'admin', 'assignment_change_requested', mac, profile=profile)
            c.commit()  # retain intent even if filesystem mutation fails
            temporary = self.root / ('.phone-manager-' + uuid.uuid4().hex)
            try:
                if not unchanged:
                    if target is not None:
                        os.symlink(os.path.relpath(target, self.root), temporary)
                    if self.link_state(mac) != expected_link:
                        raise SafeError('Symlink changed during update. Refresh before trying again.')
                    if target is None:
                        destination.unlink()  # link_state permits only an approved MAC symlink
                    else:
                        os.replace(temporary, destination)
            except OSError as e:
                self.event(c, 'admin', 'assignment_write_failed', mac, profile=profile)
                c.commit()
                if e.errno in (errno.EACCES, errno.EPERM):
                    message = 'Assignment not saved: host directory permissions prevent this app from changing the MAC symlink. Grant the container user write and traverse access to the configuration directory; see COMPOSE.md.'
                elif e.errno == errno.EROFS:
                    message = 'Assignment not saved: configuration mount is read-only. Use /config:rw and redeploy the stack.'
                elif e.errno in (errno.ENOSPC, errno.EDQUOT):
                    message = 'Assignment not saved: configuration storage is full or its quota is exceeded.'
                else:
                    message = 'Assignment not saved: filesystem operation failed. Check the configuration mount and host filesystem.'
                raise SafeError(message) from None
            finally:
                try:
                    if temporary.is_symlink():
                        temporary.unlink()
                except OSError:
                    self.event(c, 'admin', 'assignment_temp_cleanup_failed', mac)
                    c.commit()
            try:
                c.execute('UPDATE devices SET profile=? WHERE mac=?', (profile, mac))
                self.event(c, 'admin', 'assignment_cleared' if profile is None else 'assignment_applied', mac, profile=profile)
                c.commit()
            except sqlite3.Error:
                c.rollback()
                raise SafeError('The link may have changed, but inventory could not be saved. Refresh and review the assignment before retrying.') from None
            return 'cleared' if profile is None else 'applied'

    def arm(self, mac, expected_ip, ttl, expected_profile=None, *, check_only=False):
        if ttl not in dict(ARM_WINDOWS):
            raise SafeError('Choose a supported expiry.')
        with self.lock(), self.connect() as c:
            self.expire(c)
            d = c.execute('SELECT * FROM devices WHERE mac=?', (mac,)).fetchone()
            if not d or d['ip'] != expected_ip:
                raise DiscoveryError('arm_rejected_ip_changed', 'Refresh and review the current SIP address before arming.')
            if expected_profile is not None and d['profile'] != expected_profile:
                raise SafeError('Profile changed since review. Refresh before arming.')
            target = self.target(d['profile'])
            link = self.link_state(mac)
            if link == 'absent' or (self.root / link).resolve() != target:
                raise SafeError('The device symlink must match its assigned profile before arming.')
            health = c.execute('SELECT * FROM health WHERE id=1').fetchone()
            mode = 'dry_run' if self.dry_run else 'live'
            if not health or time.time() - health['beat'] > 10 or health['mode'] != mode:
                raise SafeError('Listener is unavailable or its mode differs from the web interface.')
            if check_only:
                if c.execute("SELECT 1 FROM attempts WHERE mac=? AND state IN ('armed','claimed','notify_sent')", (mac,)).fetchone():
                    raise SafeError('This device already has an active attempt.')
                return
            aid, now = uuid.uuid4().hex, time.time()
            try:
                c.execute('INSERT INTO attempts(id,mac,ip,profile,target,state,created,expires,mode) VALUES(?,?,?,?,?,?,?,?,?)',
                          (aid, mac, expected_ip, d['profile'], link, 'armed', now, now + ttl, mode))
            except sqlite3.IntegrityError:
                raise SafeError('This device already has an active attempt.') from None
            self.event(c, 'admin', 'armed', mac, aid, d['profile'])
            return aid

    def cancel(self, aid):
        with self.lock(), self.connect() as c:
            a = c.execute('SELECT * FROM attempts WHERE id=?', (aid,)).fetchone()
            if not a or a['state'] != 'armed':
                raise SafeError('Only an attempt still waiting for discovery can be cancelled.')
            self.transition(c, a, 'cancelled', 'admin')

    def expire(self, c):
        now = time.time()
        for a in c.execute("SELECT * FROM attempts WHERE state='armed' AND expires<=?", (now,)).fetchall():
            self.transition(c, a, 'expired')
        for a in c.execute("SELECT * FROM attempts WHERE state='notify_sent' AND ack_deadline<=?", (now,)).fetchall():
            self.transition(c, a, 'ack_timeout')

    def startup(self):
        with self.lock(), self.connect() as c:
            for a in c.execute("SELECT * FROM attempts WHERE state IN ('armed','claimed','notify_sent')").fetchall():
                self.transition(c, a, 'interrupted')
            self.event(c, 'listener', 'started_passive' if self.dry_run else 'started_live')

    def heartbeat(self):
        with self.lock(), self.connect() as c:
            self.expire(c)
            c.execute('INSERT OR REPLACE INTO health VALUES(1,?,?)',
                      (time.time(), 'dry_run' if self.dry_run else 'live'))


class ClosingDB:
    def __init__(self, c):
        self.c = c

    def __enter__(self):
        return self.c

    def __exit__(self, kind, value, tb):
        try:
            self.c.rollback() if kind else self.c.commit()
        finally:
            self.c.close()


def from_env():
    if not all(os.environ.get(k) for k in ('PROVISION_URL', 'VOICE_IP', 'VOICE_CIDR')):
        raise ValueError('Set site-specific PROVISION_URL, VOICE_IP and VOICE_CIDR before starting')
    url = urlsplit(URL)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password
            or url.query or url.fragment or not URL.endswith('/')
            or not URL.isascii() or any(ord(ch) <= 32 for ch in URL)):
        raise ValueError('Provisioning URL must be an ASCII HTTP(S) directory URL without credentials')
    ip = ipaddress.ip_address(VOICE_IP)
    if (ip.version != 4 or VOICE_NETWORK.version != 4 or ip not in VOICE_NETWORK
            or ip in (VOICE_NETWORK.network_address, VOICE_NETWORK.broadcast_address)):
        raise ValueError('Voice address must be a usable IPv4 address in the voice subnet')
    from .environment import json_setting
    profiles = json_setting('PROFILES_JSON') if 'PROFILES_JSON' in os.environ else os.environ.get('PROFILES_FILE', '/settings/profiles.json')
    if 'PROFILES_JSON' in os.environ and not isinstance(profiles, dict):
        raise ValueError('PROFILES_JSON must be an object mapping profile names to filenames')
    return Manager(os.environ.get('DATA_DIR', '/data'), os.environ.get('CONFIG_DIR', '/config'),
                   profiles,
                   os.environ.get('DRY_RUN', 'true') != 'false',
                   os.environ.get('ALLOW_SYMLINK_WRITES', 'false') == 'true')
