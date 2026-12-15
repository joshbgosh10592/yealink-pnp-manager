"""Keep HTTP observations separate from devices eligible for SIP and PoE actions."""
import ipaddress
import re
from urllib.parse import urlencode

from .core import MAC, VOICE_NETWORK, SafeError
from .unifi import identifier, paginated


def initialize(c):
    c.executescript("""
        CREATE TABLE IF NOT EXISTS phone_labels(
            mac TEXT PRIMARY KEY, name TEXT, extension TEXT, unifi_name TEXT);
        CREATE TABLE IF NOT EXISTS http_phones(
            mac TEXT PRIMARY KEY, ip TEXT NOT NULL, seen REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS pending_http ON http_requests(audit_id) WHERE delivery='pending';
        CREATE TABLE IF NOT EXISTS inventory_cursor(id INTEGER PRIMARY KEY, last_id INTEGER);
    """)


def refresh(c):
    # Process earlier installations' existing HTTP evidence in bounded batches.
    c.execute('BEGIN IMMEDIATE')
    rows = c.execute("""SELECT h.audit_id,h.ip,h.path,a.at FROM http_requests h
        JOIN audit a ON a.id=h.audit_id
        WHERE h.audit_id>coalesce((SELECT last_id FROM inventory_cursor WHERE id=1),0)
        AND h.method='GET' AND h.status=200 AND h.bytes>0
        AND (h.delivery='complete' OR a.actor='caddy')
        ORDER BY h.audit_id LIMIT 2000""").fetchall()
    for r in rows:
        if ipaddress.ip_address(r['ip']) not in VOICE_NETWORK:
            continue
        file = r['path'].rsplit('/', 1)[-1].lower()
        match = re.fullmatch(r'([0-9a-f]{12})\.(?:boot|cfg)', file)
        if not match or match[1] in ('000000000000', 'ffffffffffff'):
            continue
        c.execute("""INSERT INTO http_phones(mac,ip,seen) VALUES(?,?,?)
            ON CONFLICT(mac) DO UPDATE SET ip=excluded.ip,seen=excluded.seen
            WHERE excluded.seen>=http_phones.seen""", (match[1], r['ip'], r['at']))
    if rows:
        # Revisit overlapping downloads without stalling forever after a worker crash.
        pending = c.execute("""SELECT min(h.audit_id) FROM http_requests h JOIN audit a
            ON a.id=h.audit_id WHERE h.delivery='pending' AND a.at>strftime('%s','now')-300
            AND h.audit_id<=?""", (rows[-1]['audit_id'],)).fetchone()[0]
        cursor = pending - 1 if pending else rows[-1]['audit_id']
        c.execute('INSERT OR REPLACE INTO inventory_cursor VALUES(1,?)', (cursor,))
    return len(rows) == 2000


def devices(c):
    phones = [dict(r) for r in c.execute("""SELECT d.*,l.name,l.extension,l.unifi_name FROM (
        SELECT mac,ip,seen,model,firmware,port,profile FROM devices
        UNION ALL SELECT h.mac,h.ip,h.seen,NULL,NULL,NULL,NULL FROM http_phones h
        WHERE NOT EXISTS(SELECT 1 FROM devices s WHERE s.mac=h.mac)
        ) d LEFT JOIN phone_labels l ON l.mac=d.mac ORDER BY d.seen DESC LIMIT 500""")]
    for d in phones:
        # Link only to a literal voice-network address, never an arbitrary URL.
        try:
            ip = ipaddress.IPv4Address(d['ip'])
            if ip in VOICE_NETWORK and ip not in (VOICE_NETWORK.network_address, VOICE_NETWORK.broadcast_address):
                d['web_ip'] = str(ip)
        except ValueError:
            pass
        if d['port'] is None:
            # A model file is a hint only. Never treat a filename as SIP identity.
            hint = c.execute("""SELECT 1 FROM audit a JOIN http_requests h ON h.audit_id=a.id
                WHERE a.at BETWEEN ? AND ? AND h.ip=? AND h.method='GET' AND h.status=200
                AND h.bytes>0 AND (h.delivery='complete' OR a.actor='caddy')
                AND lower(h.path) LIKE '%/y000000000177.cfg' LIMIT 1""",
                (d['seen']-30, d['seen']+30, d['ip'])).fetchone()
            if hint:
                d['model'] = 'MP54 E2 (inferred)'
    return phones


def lookup(poe, mac, ip):
    config = poe.settings(mac)
    api = poe.api_factory(config)
    try:
        site = config.get('site_id')
        if not site:
            sites = paginated(api, '/sites')
            if len(sites) != 1:
                raise SafeError('Select a UniFi site or enter a name manually.')
            site = sites[0]['id']
        formatted = ':'.join(mac[i:i+2] for i in range(0, 12, 2))
        query = urlencode({'filter': "macAddress.eq('" + formatted + "')", 'limit': 2})
        page = api.request('/sites/' + identifier(site) + '/clients?' + query)
        if page['totalCount'] == 1 and len(page['data']) == 1:
            client = page['data'][0]
            name = client.get('name')
            if (client['macAddress'].replace(':','').lower() == mac and client.get('ipAddress') == ip
                    and isinstance(name, str) and name.strip() and name.isprintable()):
                return name.strip()[:80]
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    raise SafeError('No unique named UniFi client matched this MAC and IP. Enter a name manually.')


def save(m, poe, mac, form):
    if not MAC.fullmatch(mac):
        raise SafeError('Unknown phone.')
    query = """SELECT ip FROM devices WHERE mac=? UNION ALL
               SELECT ip FROM http_phones WHERE mac=? LIMIT 1"""
    with m.connect() as c:
        row = c.execute(query, (mac, mac)).fetchone()
    if not row:
        raise SafeError('Unknown phone.')
    if form.get('action') == 'lookup':
        values = (mac, lookup(poe, mac, row['ip']))
        sql = """INSERT INTO phone_labels(mac,unifi_name) VALUES(?,?)
                 ON CONFLICT(mac) DO UPDATE SET unifi_name=excluded.unifi_name"""
        event = 'unifi_name_refreshed'
    elif form.get('action') == 'save' and 'name' in form and 'extension' in form:
        name, ext = form['name'].strip(), form['extension'].strip()
        if len(name) > 80 or not name.isprintable():
            raise SafeError('Use up to 80 printable characters for the name.')
        if not re.fullmatch('[0-9]{0,16}', ext):
            raise SafeError('Enter up to 16 digits for the extension.')
        values = (mac, name or None, ext or None)
        sql = """INSERT INTO phone_labels(mac,name,extension) VALUES(?,?,?)
                 ON CONFLICT(mac) DO UPDATE SET name=excluded.name,extension=excluded.extension"""
        event = 'phone_details_saved'
    else:
        raise SafeError('Invalid phone details.')
    with m.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute(query, (mac, mac)).fetchone()['ip'] != row['ip']:
            raise SafeError('Phone address changed. Refresh and try again.')
        c.execute(sql, values)
        m.event(c, 'admin', event, mac)
