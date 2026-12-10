"""Read-only setup helper. Prints identifiers, names and PoE ports, never keys."""
import argparse
import json
from .core import SafeError
from .unifi import UniFiAPI
from uuid import UUID


def inventory(api, site=None):
    if site is not None:
        site = str(UUID(site))
    path = '/sites' if site is None else '/sites/' + site + '/devices'
    offset = 0
    result = []
    for _ in range(100):
        page = api.request(path + '?limit=200&offset=' + str(offset))
        data = page['data']
        if not isinstance(data, list) or not data and offset < page['totalCount']:
            raise SafeError('Incomplete UniFi inventory response.')
        for item in data:
            entry = {'id': item['id'], 'name': str(item.get('name', ''))[:100]}
            if site is not None:
                if 'switching' not in item.get('features', []):
                    continue
                details = api.request(path + '/' + str(UUID(item['id'])))
                entry['poe_ports'] = [p['idx'] for p in details.get('interfaces', {}).get('ports', []) if p.get('poe')]
            result.append(entry)
        offset += len(data)
        if offset >= page['totalCount']:
            return result
    raise SafeError('UniFi inventory is too large; no partial result returned.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--origin', default=__import__('os').environ.get('UNIFI_ORIGIN'), help='Local UDM HTTPS origin')
    p.add_argument('--site', help='Site UUID; omit to list sites')
    p.add_argument('--ca-file')
    args = p.parse_args()
    from urllib.parse import urlsplit
    if not args.origin:
        p.error('Set UNIFI_ORIGIN or pass --origin.')
    u = urlsplit(args.origin)
    if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path not in ('','/') or u.query or u.fragment:
        p.error('Use an HTTPS origin without credentials or a path.')
    try:
        config = {'origin':args.origin}
        import os
        if os.environ.get('UNIFI_CA_PEM'):
            config['ca_pem'] = os.environ['UNIFI_CA_PEM']
        if args.ca_file:
            config['ca_file'] = args.ca_file
        print(json.dumps(inventory(UniFiAPI(config), args.site), indent=2))
    except SafeError as e:
        p.exit(1, str(e) + '\n')
    except Exception:
        p.exit(1, 'UniFi inventory unavailable. Check origin, TLS trust, API key, site and API permissions.\n')


if __name__ == '__main__':
    main()
