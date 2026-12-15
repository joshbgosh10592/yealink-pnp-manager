"""Summarize existing audit evidence without changing SIP attempt state."""
import re
from .core import ARM_WINDOWS


def elapsed(seconds):
    seconds = max(0, round(seconds))
    minutes, seconds = divmod(seconds, 60)
    return f'{minutes}m {seconds}s' if minutes else f'{seconds}s'


def history(c, limit=20, offset=0):
    attempts = c.execute('''SELECT id,mac,ip,profile,target,state,created,expires,mode
                            FROM attempts ORDER BY created DESC,id DESC LIMIT ? OFFSET ?''',
                         (limit, offset)).fetchall()
    result = []
    for row in attempts:
        a = dict(row)
        result.append(a)
        a['window'] = dict(ARM_WINDOWS).get(round(a['expires'] - a['created']), 'Unknown')
        events = {r['event']: r['at'] for r in c.execute(
            'SELECT event,at FROM audit WHERE attempt=? ORDER BY id', (a['id'],))}
        found = next((events[k] for k in ('claimed', 'dry_run', 'blocked_config_changed',
                                          'blocked_mode_changed') if k in events), None)
        a['wait'] = elapsed(found - a['created']) if found else (
            'Waiting' if a['state'] == 'armed' else 'No discovery recorded')
        if found is None and 'discovery_ip_mismatch' in events:
            a['wait'] = 'Discovery from a different IP. Verify the address before rearming.'
        a['files'] = {}
        start = events.get('notify_sent')
        if start is None or a['mode'] != 'live':
            continue
        # The advertised URL is shared. Never attribute pre-notification reads or
        # reuse requests after another authorization for this address or device.
        end = start + 300
        later = c.execute('''SELECT min(created) FROM attempts
                             WHERE created>? AND (mac=? OR ip=?)''',
                          (a['created'], a['mac'], a['ip'])).fetchone()[0]
        if later is not None:
            end = min(end, later)
        rows = c.execute('''SELECT e.mac,e.actor,e.profile,h.path,h.target,h.status,h.bytes,h.delivery
                            FROM audit e JOIN http_requests h ON h.audit_id=e.id
                            WHERE e.at>=? AND e.at<? AND h.ip=? AND h.method='GET'
                            ORDER BY e.at,e.id''', (start, end, a['ip']))
        for h in rows:
            if h['mac'] and h['mac'] != a['mac']:
                continue
            name = h['path'].rsplit('/', 1)[-1]
            if re.fullmatch(r'y[0-9]{12}\.cfg', name, re.I):
                kind = 'Base'
            elif name.lower() == a['mac'] + '.cfg':
                kind = 'Assigned profile'
            elif name.lower().endswith('.xml'):
                kind = 'Directory'
            else:
                continue
            code = h['status']
            ok = code == 200 and h['bytes'] > 0 and (
                h['delivery'] == 'complete' or h['actor'] == 'caddy')
            if h['delivery'] in ('pending', 'interrupted'):
                label = 'Incomplete'
            elif ok:
                label = 'Served'
            elif code == 304:
                label = 'Not modified'
            elif code == 206:
                label = 'Partial'
            elif code == 200:
                label = 'Empty response'
            else:
                label = 'Not served'
            if ok and kind == 'Assigned profile':
                if h['profile'] and h['profile'] != a['profile']:
                    label, ok = 'Different profile', False
                elif not h['profile'] and h['target'] != a['target']:
                    label, ok = 'MAC file served, profile unverified', False
            # Keep a completed GET even if a retry fails later.
            if not ok and a['files'].get(kind, {}).get('ok'):
                continue
            a['files'][kind] = dict(ok=ok, label=label, status=code, name=name, target=h['target'])
    return result
