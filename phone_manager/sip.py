"""Bounded SIP PnP parser. Never log datagrams or arbitrary header values."""
import re
import socket
import signal
import time
import uuid
import ipaddress
from .core import GROUP, URL, VOICE_IP, VOICE_NETWORK, SafeError, from_env


def parse(data):
    if len(data) > 8192:
        return None
    try:
        raw = data.decode('ascii')
    except UnicodeError:
        return None
    if any(ord(ch) < 32 and ch not in '\r\n\t' for ch in raw):
        return None
    head = raw.split('\r\n\r\n', 1)[0].split('\r\n')
    if len(head) > 64 or any(len(line) > 1024 or '\r' in line or '\n' in line for line in head):
        return None
    h = {}
    for line in head[1:]:
        if ':' not in line or line.startswith((' ', '\t')):
            return None
        k, v = line.split(':', 1)
        k = k.lower()
        if k in h or not re.fullmatch(r'[a-z-]+', k):
            return None
        h[k] = v.strip()
    return head[0], h


def discovery(data, addr):
    parsed = parse(data)
    if not parsed:
        return None
    line, h = parsed
    m = re.fullmatch(r'SUBSCRIBE sip:MAC([0-9a-f]{12})@224\.0\.1\.75(?::5060)? SIP/2.0', line, re.I)
    if not m or not {'via', 'from', 'to', 'call-id', 'cseq', 'contact'}.issubset(h):
        return None
    if not re.fullmatch(r'\d{1,9} SUBSCRIBE', h['cseq']):
        return None
    if not h['call-id'] or not h['via'].startswith('SIP/2.0/UDP '):
        return None
    if h.get('event', 'ua-profile').split(';')[0].strip().lower() != 'ua-profile':
        return None
    if ';tag=' in h['to'].lower():
        return None  # only initial discoveries; do not create an in-dialog transaction
    ip = ipaddress.ip_address(addr[0])
    if ip not in VOICE_NETWORK or ip in (VOICE_NETWORK.network_address, VOICE_NETWORK.broadcast_address, ipaddress.ip_address(VOICE_IP)):
        return None
    # Persist only recognized metadata, never arbitrary User-Agent text.
    ua = h.get('user-agent', '')
    model = re.search(r'\b(?:SIP-)?(MP[0-9]{2}(?:[ -]?E2)?|T[0-9]{2}[A-Z]{0,2}|W[0-9]{2}[A-Z]?)\b', ua)
    fw = re.search(r'\b([0-9]{1,3}(?:\.[0-9]{1,3}){3})\b', ua)
    return m[1].lower(), h, model[1] if model else None, fw[1] if fw else None


def packet(lines, body=''):
    return ('\r\n'.join(lines) + '\r\n\r\n' + body).encode('ascii')


def exchange(mac, h, addr, tag, branch):
    to = h['to'] + ';tag=' + tag
    ok = packet(['SIP/2.0 200 OK', 'Via: ' + h['via'], 'From: ' + h['from'],
                 'To: ' + to, 'Call-ID: ' + h['call-id'], 'CSeq: ' + h['cseq'],
                 f'Contact: <sip:{VOICE_IP}:5060>', 'Expires: 0', 'Content-Length: 0'])
    notify = packet([f'NOTIFY sip:MAC{mac}@{addr[0]}:{addr[1]} SIP/2.0',
                     f'Via: SIP/2.0/UDP {VOICE_IP}:5060;branch={branch}',
                     'From: ' + to, 'To: ' + h['from'], 'Call-ID: ' + h['call-id'],
                     'CSeq: 2 NOTIFY', f'Contact: <sip:{VOICE_IP}:5060>', 'Max-Forwards: 70',
                     'Event: ua-profile', 'Subscription-State: terminated;reason=noresource',
                     'Content-Type: application/url', f'Content-Length: {len(URL.encode())}'], URL)
    return ok, notify


class Listener:
    def __init__(self, manager, send, delay=time.sleep):
        self.m, self.send, self.delay = manager, send, delay

    def handle(self, data, addr):
        found = discovery(data, addr)
        if not found:
            self.ack(data, addr)
            return
        mac, h, model, fw = found
        with self.m.lock():
            with self.m.connect() as c:
                self.m.expire(c)
                exists = c.execute('SELECT ip FROM devices WHERE mac=?', (mac,)).fetchone()
                if not exists and c.execute('SELECT count(*) FROM devices').fetchone()[0] >= 2000:
                    return
                c.execute('''INSERT INTO devices(mac,ip,port,model,firmware,seen) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(mac) DO UPDATE SET ip=excluded.ip,port=excluded.port,
                    model=coalesce(excluded.model,devices.model),firmware=coalesce(excluded.firmware,devices.firmware),seen=excluded.seen''',
                          (mac, addr[0], addr[1], model, fw, time.time()))
                if not exists:
                    self.m.event(c, 'listener', 'discovered', mac)
                elif exists['ip'] != addr[0]:
                    self.m.event(c, 'listener', 'sip_ip_changed', mac)
                a = c.execute("SELECT * FROM attempts WHERE mac=? AND state='armed'", (mac,)).fetchone()
                if a and a['ip'] != addr[0]:
                    if not c.execute("SELECT 1 FROM audit WHERE attempt=? AND event='discovery_ip_mismatch'", (a['id'],)).fetchone():
                        self.m.event(c, 'listener', 'discovery_ip_mismatch', mac, a['id'], a['profile'])
                    return
                if not a:
                    return
                try:
                    if self.m.link_state(mac) != a['target'] or (self.m.root / a['target']).resolve() != self.m.target(a['profile']):
                        raise SafeError('Changed target')
                except SafeError:
                    self.m.transition(c, a, 'blocked_config_changed')
                    return
                if a['mode'] != ('dry_run' if self.m.dry_run else 'live'):
                    self.m.transition(c, a, 'blocked_mode_changed')
                    return
                if self.m.dry_run:
                    self.m.transition(c, a, 'dry_run')
                    return
                tag, branch = uuid.uuid4().hex[:12], 'z9hG4bK' + uuid.uuid4().hex
                self.m.transition(c, a, 'claimed')
                c.execute('UPDATE attempts SET call_id=?,branch=?,local_tag=?,remote_from=?,port=? WHERE id=?',
                          (h['call-id'], branch, tag, h['from'], addr[1], a['id']))
            # Commit claim BEFORE network I/O: crash/retry cannot send a second exchange.
            try:
                ok, notify = exchange(mac, h, addr, tag, branch)
                self.send(ok, addr)
                self.delay(0.2)
                self.send(notify, addr)
                with self.m.connect() as c:
                    self.m.transition(c, a, 'notify_sent')
                    c.execute('UPDATE attempts SET ack_deadline=? WHERE id=?', (time.time() + 10, a['id']))
            except OSError:
                with self.m.connect() as c:
                    self.m.transition(c, a, 'send_failed')

    def ack(self, data, addr):
        p = parse(data)
        if not p:
            return
        line, h = p
        status = re.fullmatch(r'SIP/2.0 ([2-6][0-9]{2}) [^\r\n]*', line)
        if not status or h.get('cseq') != '2 NOTIFY':
            return
        with self.m.lock(), self.m.connect() as c:
            self.m.expire(c)
            for a in c.execute("SELECT * FROM attempts WHERE ip=? AND port=? AND state='notify_sent'", addr).fetchall():
                if (h.get('call-id') == a['call_id'] and
                    re.search(r'(?:^|;)branch=' + re.escape(a['branch']) + r'(?:;|$)', h.get('via', '')) and
                    re.search(r';tag=' + re.escape(a['local_tag']) + r'(?:;|$)', h.get('from', '')) and
                    h.get('to') == a['remote_from']):
                    self.m.transition(c, a, 'sip_acknowledged' if int(status[1]) < 300 else 'sip_rejected')


def main():
    from .provision_http import ProvisionProcess
    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    m = from_env()
    # Exclusive lifetime lock prevents two workers from cancelling each other's arms.
    import fcntl
    with open(m.data / 'listener.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('', 5060))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         socket.inet_aton(GROUP) + socket.inet_aton(VOICE_IP))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(VOICE_IP))
            s.settimeout(1)
            m.startup()
            with ProvisionProcess(m) as http:
                listener = Listener(m, s.sendto)
                print('SIP listener ready; mode=' + ('dry_run' if m.dry_run else 'live'), flush=True)
                last = 0
                while True:
                    if time.monotonic() - last >= 1:
                        m.heartbeat()
                        http.heartbeat()
                        last = time.monotonic()
                    try:
                        data, addr = s.recvfrom(8193)
                    except socket.timeout:
                        continue
                    listener.handle(data, addr)


if __name__ == '__main__':
    main()
