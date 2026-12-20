"""Optional local UniFi Integration API; no legacy login or automatic retries."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import ssl
import socket
import errno
import sqlite3
from urllib.error import HTTPError, URLError
import time
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener, HTTPSHandler, HTTPRedirectHandler, ProxyHandler
from uuid import UUID
from .core import ARM_WINDOWS, MAC, SafeError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SafeError('UniFi redirects are not allowed.')


def tls_verification(config):
    value = os.environ.get('UNIFI_VERIFY_TLS')
    if value is not None:
        if value not in ('true', 'false'):
            raise SafeError('UNIFI_VERIFY_TLS must be exactly true or false.')
        return value == 'true'
    value = config.get('verify_tls', True)
    if type(value) is not bool:
        raise SafeError('UniFi verify_tls must be a boolean.')
    return value


class UniFiAPI:
    def __init__(self, config):
        self.base = config['origin'].rstrip('/') + '/proxy/network/integration/v1'
        try:
            key = (os.environ['UNIFI_API_KEY'] if 'UNIFI_API_KEY' in os.environ else
                   Path(config.get('api_key_file', '/secrets/unifi-api-key')).read_text()).strip()
        except OSError:
            raise SafeError('UniFi API key is unavailable. Set UNIFI_API_KEY in the web service.') from None
        if not key or len(key) > 4096 or any(c.isspace() for c in key):
            raise SafeError('UniFi API key is empty or malformed. Set UNIFI_API_KEY and redeploy.')
        self.key = key
        verify = tls_verification(config)
        try:
            if verify:
                context = ssl.create_default_context(cafile=config.get('ca_file'))
                if config.get('ca_pem'):
                    context.load_verify_locations(cadata=config['ca_pem'])
            else:
                # Explicit per-connection opt-out; never alter global TLS defaults.
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
        except (OSError, ValueError):
            raise SafeError('UniFi CA certificate could not be loaded. Check the complete PEM certificate in UNIFI_CA_PEM.') from None
        self.deadline = time.monotonic() + 18
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect())

    def request(self, path, body=None):
        try:
            req = Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'X-API-Key': self.key, 'Accept': 'application/json',
                                   'Content-Type': 'application/json'},
                          method='GET' if body is None else 'POST')
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            with self.opener.open(req, timeout=min(5, remaining)) as response:
                if not 200 <= response.status < 300:
                    raise ValueError()
                if body is not None:
                    return None  # Do not log or depend on command response contents.
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError()
                return json.loads(raw)
        except SafeError:
            raise
        except HTTPError as e:
            message = {
                401: 'UniFi rejected the API key (HTTP 401). Use a local Network Integration key and redeploy after changing it.',
                403: 'UniFi denied API access (HTTP 403). Check key permissions and console access restrictions.',
                404: 'UniFi API endpoint was not found (HTTP 404). Use the local UDM HTTPS origin without /network or /proxy paths.',
                429: 'UniFi rate limit reached (HTTP 429). Wait before trying again.',
            }.get(e.code, 'UniFi returned an HTTP error. Check the console API availability.')
            e.close()
            raise SafeError(message) from None
        except (URLError, OSError) as e:
            reason = e.reason if isinstance(e, URLError) else e
            if isinstance(reason, ssl.SSLCertVerificationError):
                code = getattr(reason, 'verify_code', None)
                if code in (62, 64):
                    message = 'UniFi certificate name does not match UNIFI_ORIGIN. Use a hostname/IP covered by the certificate.'
                elif code in (9, 10):
                    message = 'UniFi certificate is expired or not yet valid. Check the certificate and system clocks.'
                else:
                    message = 'UniFi certificate verification failed. Supply its verified issuing CA in UNIFI_CA_PEM and use a matching hostname.'
            elif isinstance(reason, ssl.SSLError):
                message = 'UniFi TLS handshake failed. Check the console HTTPS configuration.'
            elif isinstance(reason, socket.gaierror):
                message = 'UniFi hostname could not be resolved. Check UNIFI_ORIGIN and container DNS.'
            elif isinstance(reason, (TimeoutError, socket.timeout)):
                message = 'UniFi connection or discovery timed out. Check routing, firewall rules and console availability from the management network.'
            elif getattr(reason, 'errno', None) == errno.ECONNREFUSED:
                message = 'UniFi HTTPS connection was refused. Check the address, port and console HTTPS service.'
            else:
                message = 'UniFi connection failed. Check routing and firewall access from the management container.'
            raise SafeError(message) from None
        except (ValueError, TypeError, KeyError):
            raise SafeError('UniFi returned an invalid or oversized API response. Check the local Network API endpoint.') from None


def identifier(value):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise SafeError('Invalid UniFi selection. Reload the selection page.') from None


def paginated(api, path):
    result, offset = [], 0
    for _ in range(100):
        page = api.request(path + '?limit=200&offset=' + str(offset))
        try:
            data, total = page['data'], page['totalCount']
            if not isinstance(data, list) or type(total) is not int or total < 0 or not data and offset < total:
                raise ValueError()
            result.extend(data)
            offset += len(data)
            if offset >= total:
                return result
        except (ValueError, TypeError, KeyError):
            raise SafeError('UniFi returned an incomplete inventory response.') from None
    raise SafeError('UniFi inventory exceeds the supported size; no partial selection is offered.')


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
        c['verify_tls'] = tls_verification(c)
        c['site_id'] = str(UUID(c['site_id'])) if c.get('site_id') else ''
        if c['phones'] and not c['site_id']:
            raise ValueError()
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

            c.execute('''CREATE TABLE IF NOT EXISTS restart_plans (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, ttl INTEGER NOT NULL)''')
            c.execute('''CREATE TABLE IF NOT EXISTS poe_mappings (
                controller TEXT NOT NULL, mac TEXT NOT NULL, site TEXT NOT NULL,
                device TEXT NOT NULL, port INTEGER NOT NULL, version TEXT NOT NULL,
                PRIMARY KEY(controller,mac), UNIQUE(controller,site,device,port))''')

            c.execute('''CREATE TABLE IF NOT EXISTS poe_switch_names (
                controller TEXT NOT NULL, site TEXT NOT NULL, device TEXT NOT NULL,
                label TEXT NOT NULL, PRIMARY KEY(controller,site,device))''')

    def remember_switches(self, config, site, switches):
        with self.m.connect() as c:
            c.executemany('INSERT OR REPLACE INTO poe_switch_names VALUES(?,?,?,?)',
                          [(self.controller(config), site, d['id'], str(d['name'])[:100]) for d in switches])

    def assigned_ports(self):
        # Dashboard uses saved metadata only; a controller outage must not stall it.
        try:
            config = self.settings()
        except SafeError:
            return {}
        controller = self.controller(config)
        with self.m.connect() as c:
            mappings = {r['mac']:dict(r) for r in c.execute('SELECT * FROM poe_mappings WHERE controller=?', (controller,))}
            names = {(r['site'],r['device']):r['label'] for r in c.execute('SELECT * FROM poe_switch_names WHERE controller=?', (controller,))}
        for mac, target in config['phones'].items():
            mappings[mac] = {'site':config['site_id'], 'device':target['device_id'], 'port':target['port']}
        return {mac:{'label':names.get((r['site'],r['device'])), 'device':r['device'], 'port':r['port']}
                for mac,r in mappings.items()}

    def settings(self, mac=None):
        config = self.config_loader()
        if config is None:
            raise SafeError('UniFi is not configured. See UNIFI.md.')
        # Compose mappings remain authoritative; otherwise use the GUI selection
        # scoped to the exact controller origin, never to a different UDM.
        config = json.loads(json.dumps(config))
        if mac and mac not in config['phones']:
            with self.m.connect() as c:
                row = c.execute('SELECT * FROM poe_mappings WHERE controller=? AND mac=?',
                                (self.controller(config), mac)).fetchone()
            if row:
                config['site_id'] = row['site']
                config['phones'][mac] = {'device_id':row['device'], 'port':row['port'], 'direct_phone_port':True}
                config['mapping_version'] = row['version']
        return config

    @staticmethod
    def controller(config):
        return config['origin'].rstrip('/').lower()

    def selection(self, mac, site='', device=''):
        try:
            return self._selection(mac, site, device)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SafeError('UniFi inventory response is incompatible. Check the local Network API version.') from None

    def _selection(self, mac, site='', device=''):
        config = self.settings()
        with self.m.connect() as c:
            if not c.execute('SELECT 1 FROM devices WHERE mac=?', (mac,)).fetchone():
                raise SafeError('Unknown phone.')
        api = self.api_factory(config)
        sites = [{'id':identifier(x['id']), 'name':str(x.get('name', 'Site'))[:100]}
                 for x in paginated(api, '/sites')]
        site = identifier(site) if site else (sites[0]['id'] if len(sites) == 1 else '')
        if site and site not in {x['id'] for x in sites}:
            raise SafeError('The selected site is no longer available.')
        switches, ports = [], []
        if site:
            switches = [{'id':identifier(x['id']), 'name':str(x.get('name', 'Switch'))[:100]}
                        for x in paginated(api, '/sites/' + site + '/devices') if 'switching' in x.get('features', [])]
            self.remember_switches(config, site, switches)
        if device:
            device = identifier(device)
            if device not in {x['id'] for x in switches}:
                raise SafeError('The selected switch is not available in this site.')
            details = api.request('/sites/' + site + '/devices/' + device)
            for port in details.get('interfaces', {}).get('ports', []):
                if type(port.get('idx')) is int and port['idx'] > 0 and port.get('poe'):
                    ports.append({'idx':port['idx'], 'state':port.get('state', 'UNKNOWN'),
                                  'powered':port['poe'].get('enabled') is True and port['poe'].get('state') == 'UP'})
        effective = self.settings(mac)
        return {'sites':sites, 'switches':switches, 'ports':ports, 'site':site, 'device':device,
                'revision':self.revision(config), 'locked':mac in config['phones'],
                'current':effective['phones'].get(mac), 'current_site':effective.get('site_id', ''),
                'verify_tls':tls_verification(config)}

    def save_mapping(self, mac, site, device, port, revision):
        config = self.settings()
        if self.revision(config) != revision:
            raise SafeError('UniFi settings changed. Reload the selection page.')
        if mac in config['phones']:
            raise SafeError('This phone is mapped in Compose. Remove its JSON entry and redeploy before selecting it here.')
        site, device = identifier(site), identifier(device)
        try:
            port = int(port)
            if not 1 <= port <= 65535:
                raise ValueError()
        except (ValueError, TypeError):
            raise SafeError('Select a valid PoE port.') from None
        for target in config['phones'].values():
            if config['site_id'] == site and target['device_id'] == device and target['port'] == port:
                raise SafeError('This port is already assigned to another phone in Compose.')
        candidate = json.loads(json.dumps(config))
        candidate['site_id'] = site
        candidate['phones'][mac] = {'device_id':device, 'port':port, 'direct_phone_port':True}
        self.inspect(candidate, mac)  # Read-only recheck, no power-cycle command.
        # Serialize mapping changes against physical command validation/sending.
        with self.mapping_lock(), self.m.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                c.execute('''INSERT INTO poe_mappings VALUES(?,?,?,?,?,?)
                    ON CONFLICT(controller,mac) DO UPDATE SET site=excluded.site,
                    device=excluded.device,port=excluded.port,version=excluded.version''',
                    (self.controller(config), mac, site, device, port, secrets.token_hex(16)))
            except sqlite3.IntegrityError:
                raise SafeError('This port is already assigned to another phone.') from None
            c.execute("UPDATE poe_actions SET state='superseded' WHERE mac=? AND state IN ('preview','combined_preview')", (mac,))
            self.m.event(c, 'admin', 'poe_mapping_saved', mac)

    def mapping_lock(self):
        import contextlib
        import fcntl
        @contextlib.contextmanager
        def lock():
            with open(self.m.data / 'poe-mapping.lock', 'a') as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise SafeError('Another UniFi action is in progress. Wait for it to finish before trying again.') from None
                yield
        return lock()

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
            label = str(device.get('name', 'Switch'))[:100]
            self.remember_switches(config, config['site_id'], [{'id':target['device_id'], 'name':label}])
            return api, d['ip'], label
        except SafeError:
            raise
        except Exception:
            raise SafeError('UniFi response or connection is incompatible; no command sent.') from None

    def preview(self, mac):
        config = self.settings(mac)
        _, ip, label = self.inspect(config, mac)
        target, now, aid = config['phones'][mac], time.time(), secrets.token_hex(24)
        with self.m.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE poe_actions SET state='superseded' WHERE mac=? AND state IN ('preview','combined_preview')", (mac,))
            c.execute('INSERT INTO poe_actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (aid, mac, ip, config['site_id'], target['device_id'], target['port'], label,
                       self.revision(config), self.mode(), now, now + 120, None, 'preview'))
            self.m.event(c, 'admin', 'poe_preview', mac, aid)
            result = dict(c.execute('SELECT * FROM poe_actions WHERE id=?', (aid,)).fetchone())
            result['verify_tls'] = tls_verification(config)
            return result

    def plan(self, profile, ttl, mac=None):
        """Snapshot every assigned SIP device, including those outside the dashboard limit."""
        if profile not in self.m.profiles or ttl not in dict(ARM_WINDOWS):
            raise SafeError('Choose a profile and a supported window.')
        with self.m.connect() as c:
            devices = c.execute("""SELECT d.mac,d.ip,coalesce(l.name,l.unifi_name,d.model) AS name,l.extension
                FROM devices d LEFT JOIN phone_labels l ON l.mac=d.mac
                WHERE d.profile=? AND (? IS NULL OR d.mac=?) ORDER BY d.mac""",
                (profile, mac, mac)).fetchall()
        if not devices:
            raise SafeError('No SIP phones match this assignment. Refresh and check the saved profile.')
        mode = self.mode()
        items = []
        with self.mapping_lock(), self.m.connect() as c:
            ports = self.assigned_ports()
            now = time.time()
            for device in devices:
                item = dict(device)
                items.append(item)
                key = item['mac']
                try:
                    config = self.settings(key)
                    target = config['phones'].get(key)
                    if not target:
                        raise SafeError('No approved PoE port.')
                    label = ports.get(key, {}).get('label') or target['device_id']
                    aid = secrets.token_hex(24)
                    c.execute("UPDATE poe_actions SET state='superseded' WHERE mac=? AND state IN ('preview','combined_preview')", (key,))
                    c.execute('INSERT INTO poe_actions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                              (aid, key, item['ip'], config['site_id'], target['device_id'], target['port'],
                               label, self.revision(config), mode, now, now+300, None, 'combined_preview'))
                    c.execute('INSERT INTO restart_plans VALUES(?,?,?)', (aid, profile, ttl))
                    self.m.event(c, 'admin', 'combined_preview', key, aid, profile)
                    item.update(id=aid, switch=label, port=target['port'], verified=tls_verification(config))
                except SafeError as exc:
                    item['error'] = str(exc)
        return dict(items=items, mode=mode, profile=profile, window=dict(ARM_WINDOWS)[ttl])

    def finish(self, row, state):
        with self.m.connect() as c:
            c.execute('UPDATE poe_actions SET state=? WHERE id=?', (state, row['id']))
            self.m.event(c, 'admin', 'poe_' + state, row['mac'], row['id'])

    def execute(self, aid, *, combined=False):
        with self.mapping_lock():
            return self._execute(aid, combined)

    def _execute(self, aid, combined):
        # Commit the one-use claim before any network I/O. A crash leaves an
        # indeterminate claim, never an automatic retry of a physical action.
        with self.m.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM poe_actions WHERE id=?', (aid,)).fetchone()
            if not row or row['state'] != ('combined_preview' if combined else 'preview'):
                raise SafeError('Preview already used or unavailable. Review the history.')
            plan = c.execute('SELECT * FROM restart_plans WHERE id=?', (aid,)).fetchone() if combined else None
            if combined and not plan:
                raise SafeError('Missing combined authorization.')
            now = time.time()
            if row['expires'] <= now:
                raise SafeError('Preview expired. Review the port again.')
            if c.execute('SELECT 1 FROM poe_actions WHERE site=? AND device=? AND port=? AND claimed>?',
                         (row['site'], row['device'], row['port'], now - 60)).fetchone():
                raise SafeError('Wait one minute before requesting another action on this port.')
            c.execute("UPDATE poe_actions SET state='claimed',claimed=? WHERE id=?", (now, aid))
            self.m.event(c, 'admin', 'poe_claimed', row['mac'], aid)
        try:
            config = self.settings(row['mac'])
            if self.revision(config) != row['revision'] or self.mode() != row['mode']:
                raise SafeError('Settings or mode changed. Review the port again.')
            api, ip, _ = self.inspect(config, row['mac'])
            if ip != row['ip']:
                raise SafeError('Phone IP changed. Review the port again.')
        except Exception:
            self.finish(row, 'blocked')
            raise SafeError('Recheck failed or settings changed; no power-cycle command sent. Preview again.') from None
        if combined:
            try:
                if time.time() >= row['expires']:
                    raise SafeError('Review expired. Review the phones again.')
                self.m.arm(row['mac'], ip, plan['ttl'], plan['profile'], check_only=row['mode']=='dry_run')
            except SafeError as exc:
                self.finish(row, 'blocked')
                raise SafeError('No restart sent. ' + str(exc)) from None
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
        if combined:
            return 'Armed once. UniFi accepted the restart request. Check provisioning history for downloads.'
        return 'UniFi accepted the PoE request. This does not confirm that the phone restarted or applied provisioning.'
