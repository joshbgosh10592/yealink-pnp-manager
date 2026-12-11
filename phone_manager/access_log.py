"""Read bounded, metadata-only Caddy access logs. Never read phone config files."""
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import unquote, urlsplit

MAX_LINE = 8192
MAX_BYTES = 2 * 1024 * 1024
MAX_LINES = 2000
MAX_FILES = 32
LOGGER = 'http.log.access.phone_provisioning'


def outcome(method, status, actor="caddy", delivery=None):
    if delivery == "pending":
        return "Response started; completion unknown"
    if delivery == "interrupted":
        return "Transfer interrupted; completion not confirmed"
    if status == 304:
        return 'Not modified (no file body)'
    if 200 <= status < 300:
        if method == 'HEAD':
            return 'Headers only (no file body)'
        if status == 206:
            return 'Partial content served'
        if status == 200:
            return 'Served by Caddy' if actor == 'caddy' else 'Served by listener'
        return 'Successful response'
    if 300 <= status < 400:
        return 'Redirect (not a file download)'
    if status == 404:
        return 'File not found'
    if status in (401, 403):
        return 'Access denied'
    return 'HTTP error'


class AccessLog:
    def __init__(self, manager, directory='', provision_url=None):
        self.m = manager
        self.directory = Path(directory) if directory else None
        self.origin = urlsplit(provision_url or os.environ.get('PROVISION_URL', 'http://provisioning.example.invalid/'))
        with self.m.connect() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS http_requests (
                    digest TEXT PRIMARY KEY, audit_id INTEGER NOT NULL UNIQUE,
                    ip TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL,
                    status INTEGER NOT NULL, bytes INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS http_log_cursors (
                    source TEXT PRIMARY KEY, offset INTEGER NOT NULL,
                    prefix_len INTEGER NOT NULL, prefix_hash TEXT NOT NULL,
                    discarding INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS audit_by_time ON audit(at DESC, id DESC);
            ''')
            c.execute('BEGIN IMMEDIATE')
            columns = {r['name'] for r in c.execute('PRAGMA table_info(http_requests)')}
            for name in ('target', 'delivery'):
                if name not in columns:
                    c.execute('ALTER TABLE http_requests ADD COLUMN ' + name + ' TEXT')
            c.execute('CREATE TABLE IF NOT EXISTS provision_http_health (id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL, beat REAL NOT NULL)')

    def parse(self, raw):
        """Return only allowlisted metadata. Discard raw input and all headers."""
        try:
            e = json.loads(raw)
            if not isinstance(e, dict) or e.get('logger') != LOGGER:
                return None
            r = e['request']
            if not isinstance(r, dict) or r.get('method') not in ('GET', 'HEAD'):
                return None
            if r.get('host', '').lower() != self.origin.netloc.lower():
                return None
            ip = str(ipaddress.ip_address(r['remote_ip']))
            ts, status, size = e['ts'], e['status'], e['size']
            if type(ts) not in (int, float) or not math.isfinite(ts) or not 946684800 <= ts <= time.time() + 300:
                return None
            if type(status) is not int or not 200 <= status <= 599:
                return None
            if type(size) is not int or not 0 <= size < 2**63:
                return None
            uri = r['uri']
            if not isinstance(uri, str) or not uri.startswith('/') or uri.startswith('//'):
                return None
            path = unquote(urlsplit(uri).path, errors='strict')
            # No queries, fragments, control characters, encoded delimiters or arbitrary extensions.
            if len(path) > 240 or not re.fullmatch(r'/[A-Za-z0-9_./-]+\.(?:cfg|boot|xml)', path, re.IGNORECASE):
                return None
            if any(p in ('.', '..', '') for p in path[1:].split('/')):
                return None
            if not path.startswith(unquote(self.origin.path or '/')):
                return None
            return (float(ts), ip, r['method'], path, status, size)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return None

    def save(self, c, raw):
        row = self.parse(raw)
        if row is None:
            return False
        # Identity includes the full original record's digest, never its contents.
        # Re-reading a rotated/copied file cannot duplicate an event.
        digest = hashlib.sha256(raw.rstrip(b'\r\n')).hexdigest()
        if c.execute('SELECT 1 FROM http_requests WHERE digest=?', (digest,)).fetchone():
            return False
        at, ip, method, path, status, size = row
        # IP correlation is best-effort only, and only near a recorded discovery.
        matches = c.execute('SELECT mac FROM devices WHERE ip=? AND ABS(seen-?)<=300', (ip, at)).fetchall()
        mac = matches[0]['mac'] if len(matches) == 1 else None
        event = c.execute('INSERT INTO audit(at,actor,event,mac) VALUES(?,?,?,?)',
                          (at, 'caddy', 'http_request', mac))
        c.execute('INSERT INTO http_requests(digest,audit_id,ip,method,path,status,bytes) VALUES(?,?,?,?,?,?,?)',
                  (digest, event.lastrowid, ip, method, path, status, size))
        return True

    def sync(self):
        """On dashboard refresh, import a bounded batch under a cross-worker DB lock."""
        result = {'state': 'disabled', 'added': 0, 'skipped': 0, 'pending': False}
        if self.directory is None:
            return result
        result['state'] = 'ready'
        try:
            files = []
            with os.scandir(self.directory) as entries:
                for count, entry in enumerate(entries):
                    if count >= 512:
                        result['state'] = 'too_many_files'
                        return result
                    if entry.name == 'access.log' or re.fullmatch(r'access-[0-9T:.Z+-]+(?:-[a-z]+)?\.log', entry.name):
                        files.append(entry.path)
            if len(files) > MAX_FILES:
                result['state'] = 'too_many_files'
                return result
            if not files:
                result['state'] = 'waiting'
                return result
            # Rotations first; active file last. Caddy timestamps sort chronologically.
            files.sort(key=lambda p: (Path(p).name == 'access.log', p))
            budget, lines = MAX_BYTES, 0
            with self.m.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                for path in files:
                    if budget <= MAX_LINE or lines >= MAX_LINES:
                        result['pending'] = True
                        break
                    try:
                        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        continue  # Rotation raced with directory listing; next refresh finds it.
                    with os.fdopen(fd, 'rb') as f:
                        info = os.fstat(f.fileno())
                        if not stat.S_ISREG(info.st_mode):
                            result['state'] = 'unsafe_file'
                            continue
                        source = hashlib.sha256(str(self.directory.absolute()).encode()).hexdigest() + ':' + str(info.st_dev) + ':' + str(info.st_ino)
                        cur = c.execute('SELECT * FROM http_log_cursors WHERE source=?', (source,)).fetchone()
                        offset, discarding = 0, False
                        if cur and info.st_size >= cur['offset']:
                            prefix = f.read(cur['prefix_len'])
                            if hashlib.sha256(prefix).hexdigest() == cur['prefix_hash']:
                                offset, discarding = cur['offset'], bool(cur['discarding'])
                        f.seek(offset)
                        while budget > MAX_LINE and lines < MAX_LINES:
                            start = f.tell()
                            raw = f.readline(MAX_LINE + 1)
                            budget -= len(raw)
                            if not raw:
                                break
                            if discarding or len(raw) > MAX_LINE:
                                discarding = not raw.endswith(b'\n')
                                offset = f.tell()
                                lines += 1
                                result['skipped'] += 1
                                continue
                            if not raw.endswith(b'\n'):
                                f.seek(start)  # Incomplete append: retry only when newline arrives.
                                result['pending'] = True
                                break
                            offset = f.tell()
                            lines += 1
                            if self.save(c, raw):
                                result['added'] += 1
                        if offset < os.fstat(f.fileno()).st_size:
                            result['pending'] = True
                        f.seek(0)
                        prefix = f.read(min(offset, 256))
                        c.execute('INSERT OR REPLACE INTO http_log_cursors VALUES(?,?,?,?,?)',
                                  (source, offset, len(prefix), hashlib.sha256(prefix).hexdigest(), int(discarding)))
        except FileNotFoundError:
            result['state'] = 'missing'
        except PermissionError:
            result['state'] = 'permission'
        except OSError:
            result['state'] = 'unavailable'
        return result
