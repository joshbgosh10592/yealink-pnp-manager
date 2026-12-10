"""Optional local UniFi Integration API; no legacy login or automatic retries."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import ssl
import time
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler
from uuid import UUID
from .core import MAC, SafeError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SafeError('UniFi redirects are not allowed.')


class UniFiAPI:
    def __init__(self, config):
        self.base = config['origin'].rstrip('/') + '/proxy/network/integration/v1'
        key = (os.environ['UNIFI_API_KEY'] if 'UNIFI_API_KEY' in os.environ else
               Path(config.get('api_key_file', '/secrets/unifi-api-key')).read_text()).strip()
        if not key or len(key) > 4096 or any(c.isspace() for c in key):
            raise SafeError('UniFi API key file is invalid.')
        self.key = key
        context = ssl.create_default_context(cafile=config.get('ca_file'))
        if config.get('ca_pem'):
            context.load_verify_locations(cadata=config['ca_pem'])
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())

    def request(self, path, body=None):
        try:
            req = Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'X-API-Key': self.key, 'Accept': 'application/json',
                                   'Content-Type': 'application/json'},
                          method='GET' if body is None else 'POST')
            with self.opener.open(req, timeout=5) as response:
                if not 200 <= response.status < 300:
                    raise ValueError()
                if body is not None:
                    return None  # Do not log or depend on command response contents.
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError()
                return json.loads(raw)
        except Exception:
            raise SafeError('UniFi request failed. Check connectivity, certificate trust and API permissions.') from None


def read_config():
    path = Path(os.environ.get('UNIFI_CONFIG_FILE', '/settings/unifi.json'))
    if 'UNIFI_ORIGIN' in os.environ:
        if not os.environ['UNIFI_ORIGIN'].strip():
            return None
    elif not path.exists():
        return None
    try:
        if 'UNIFI_ORIGIN' in os.environ:
            c = {'origin':os.environ['UNIFI_ORIGIN'], 'site_id':os.environ.get('UNIFI_SITE_ID', ''),
                 'phones':json.loads(os.environ.get('UNIFI_PHONES_JSON', '{}'))}
            if os.environ.get('UNIFI_CA_PEM'):
                c['ca_pem'] = os.environ['UNIFI_CA_PEM']
        else:
            c = json.loads(path.read_text())
        p = urlsplit(c['origin'])
        if p.scheme != 'https' or not p.hostname or p.username or p.password or p.path not in ('', '/') or p.query or p.fragment:
            raise ValueError()
        c['site_id'] = str(UUID(c['site_id']))
        pairs = set()
        for mac, target in c['phones'].items():
            if not MAC.fullmatch(mac) or target.get('direct_phone_port') is not True:
                raise ValueError()
            target['device_id'] = str(UUID(target['device_id']))
            port = target['port']
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError()
            pair = (target['device_id'], port)
            if pair in pairs:
                raise ValueError()
            pairs.add(pair)
        return c
    except Exception:
        raise SafeError('UniFi settings are invalid; controls are disabled.') from None


class PoE:
    def __init__(self, manager, config_loader=read_config, api_factory=UniFiAPI):
        self.m, self.config_loader, self.api_factory = manager, config_loader, api_factory
        with manager.connect() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS poe_actions (
                id TEXT PRIMARY KEY, mac TEXT NOT NULL, ip TEXT NOT NULL,
                site TEXT NOT NULL, device TEXT NOT NULL, port INTEGER NOT NULL,
                label TEXT NOT NULL, revision TEXT NOT NULL, mode TEXT NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL, claimed REAL,
                state TEXT NOT NULL)''')

    def settings(self):
        config = self.config_loader()
        if config is None:
            raise SafeError('UniFi is not configured. See UNIFI.md.')
        return config

    def mode(self):
        return 'live' if not self.m.dry_run and os.environ.get('UNIFI_ALLOW_POWER_CYCLE') == 'true' else 'dry_run'

    @staticmethod
    def revision(config):
        return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()

    def inspect(self, config, mac):
        target = config['phones'].get(mac)
        if not target:
            raise SafeError('This phone has no approved direct PoE port mapping.')
        with self.m.connect() as c:
            d = c.execute('SELECT ip FROM devices WHERE mac=?', (mac,)).fetchone()
        if not d:
            raise SafeError('Unknown phone.')
        try:
            api = self.api_factory(config)
            prefix = '/sites/' + config['site_id']
            colon_mac = ':'.join(mac[i:i+2] for i in range(0, 12, 2))
            query = urlencode({'filter': "macAddress.eq('" + colon_mac + "')", 'limit': 2})
            page = api.request(prefix + '/clients?' + query)
            clients = page['data']
            if page['totalCount'] != 1 or len(clients) != 1:
                raise SafeError('UniFi must report exactly one connected client for this MAC.')
            client = clients[0]
            if (client.get('type') != 'WIRED' or client.get('macAddress', '').replace(':', '').lower() != mac
                    or client.get('ipAddress') != d['ip'] or client.get('uplinkDeviceId') != target['device_id']):
                raise SafeError('UniFi client does not match the reviewed phone IP and approved switch.')
            device = api.request(prefix + '/devices/' + target['device_id'])
            ports = [p for p in device['interfaces']['ports'] if p['idx'] == target['port']]
            if (device.get('id') != target['device_id'] or device.get('state') != 'ONLINE'
                    or 'switching' not in device.get('features', {}) or len(ports) != 1):
                raise SafeError('Approved switch or port is unavailable.')
            port = ports[0]
            if port.get('state') != 'UP' or port.get('poe', {}).get('enabled') is not True or port['poe'].get('state') != 'UP':
                raise SafeError('Approved port is not actively supplying PoE.')
            return api, d['ip'], str(device.get('name', 'Switch'))[:100]
        except SafeError:
            raise
        except Exception:
            raise SafeError('UniFi response or connection is incompatible; no command sent.') from None

    def preview(self, mac):
        config = self.settings()
        _, ip, label = self.inspect(config, mac)
        target, now, aid = config['phones'][mac], time.time(), secrets.token_hex(24)
        with self.m.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE poe_actions SET state='superseded' WHERE mac=? AND state='preview'", (mac,))
            c.execute('INSERT INTO poe_actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (aid, mac, ip, config['site_id'], target['device_id'], target['port'], label,
                       self.revision(config), self.mode(), now, now + 120, None, 'preview'))
            self.m.event(c, 'admin', 'poe_preview', mac, aid)
            return dict(c.execute('SELECT * FROM poe_actions WHERE id=?', (aid,)).fetchone())

    def finish(self, row, state):
        with self.m.connect() as c:
            c.execute('UPDATE poe_actions SET state=? WHERE id=?', (state, row['id']))
            self.m.event(c, 'admin', 'poe_' + state, row['mac'], row['id'])

    def execute(self, aid):
        # Commit the one-use claim before any network I/O. A crash leaves an
        # indeterminate claim, never an automatic retry of a physical action.
        with self.m.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM poe_actions WHERE id=?', (aid,)).fetchone()
            if not row or row['state'] != 'preview':
                raise SafeError('Preview already used or unavailable. Review the history.')
            now = time.time()
            if row['expires'] <= now:
                raise SafeError('Preview expired. Review the port again.')
            if c.execute('SELECT 1 FROM poe_actions WHERE site=? AND device=? AND port=? AND claimed>?',
                         (row['site'], row['device'], row['port'], now - 60)).fetchone():
                raise SafeError('Wait one minute before requesting another action on this port.')
            c.execute("UPDATE poe_actions SET state='claimed',claimed=? WHERE id=?", (now, aid))
            self.m.event(c, 'admin', 'poe_claimed', row['mac'], aid)
        try:
            config = self.settings()
            if self.revision(config) != row['revision'] or self.mode() != row['mode']:
                raise SafeError('Settings or mode changed. Review the port again.')
            api, ip, _ = self.inspect(config, row['mac'])
            if ip != row['ip']:
                raise SafeError('Phone IP changed. Review the port again.')
        except Exception:
            self.finish(row, 'blocked')
            raise SafeError('Recheck failed or settings changed; no power-cycle command sent. Preview again.') from None
        if row['mode'] == 'dry_run':
            self.finish(row, 'dry_run')
            return 'Simulation complete. No PoE command was sent.'
        try:
            api.request('/sites/' + row['site'] + '/devices/' + row['device'] +
                        '/interfaces/ports/' + str(row['port']) + '/actions', {'action': 'POWER_CYCLE'})
        except Exception:
            self.finish(row, 'outcome_unknown')
            return 'UniFi command outcome is unknown. Check the phone and UniFi before any new attempt; no retry was sent.'
        self.finish(row, 'accepted')
        return 'UniFi accepted the PoE request. This does not confirm that the phone restarted or applied provisioning.'
