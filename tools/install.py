#!/usr/bin/env python3
"""Interactive Linux installer/updater. Standard library only; never runs on import."""
import argparse
import datetime
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

DEFAULT_IMAGE = 'ghcr.io/joshbgosh10592/yealink-pnp-manager:v0.2.0'
DEFAULT_INSTALL = Path('/opt/yealink-pnp-manager')
PROJECT = 'yealink-pnp-manager'


class SetupError(Exception):
    pass


def run(args, capture=True):
    result = subprocess.run([str(x) for x in args], text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        # Docker/Caddy errors can contain existing settings. Do not echo them.
        raise SetupError('Command failed: ' + ' '.join(str(x) for x in args[:2]) +
                         '. Check that service locally; its output was not copied into setup logs.')
    return result.stdout.strip() if capture else ''


def ask(label, default=None):
    value = input(label + (f' [{default}]' if default else '') + ': ').strip()
    value = value or default
    if not value:
        raise SetupError('A value is required. Rerun setup when it is available.')
    return value


def choose(label, options):
    if not options:
        raise SetupError('No suitable ' + label + ' found.')
    for i, value in enumerate(options, 1):
        print(f'  {i}. {value}')
    selected = ask(label + ' number', '1')
    if not selected.isdigit() or not 1 <= int(selected) <= len(options):
        raise SetupError('Invalid selection.')
    return options[int(selected) - 1]


def validate_url(value, management=False):
    u = urlsplit(value)
    if (not value.isascii() or any(ord(x) <= 32 for x in value) or
            u.scheme not in ('http', 'https') or not u.hostname or
            u.username or u.password or u.query or u.fragment):
        raise SetupError('Use an HTTP(S) URL without credentials, query, or fragment.')
    if management:
        if (u.scheme != 'https' or u.path not in ('', '/') or u.port is not None or
                not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?', u.hostname)):
            raise SetupError('Use an HTTPS management hostname without a port or additional path.')
        return value[:-1] if value.endswith('/') else value
    return value if value.endswith('/') else value + '/'


def validate_voice(ip, cidr):
    network = ipaddress.ip_network(cidr)
    address = ipaddress.ip_address(ip)
    if (address.version != 4 or network.version != 4 or address not in network or
            address in (network.network_address, network.broadcast_address)):
        raise SetupError('Voice IP must be a usable IPv4 address in the selected subnet.')
    return str(address), str(network)


def validate_profile(root, target):
    p = Path(target)
    if p.is_absolute() or '..' in p.parts:
        raise SetupError('Profile targets must be relative to the existing configuration directory.')
    try:
        resolved = (root / p).resolve(strict=True)
        resolved.relative_to(root.resolve())
        if not resolved.is_file() or resolved.suffix != '.cfg':
            raise ValueError()
    except (ValueError, OSError, RuntimeError):
        raise SetupError('A profile must resolve to an existing .cfg inside the directory.') from None
    return target


def image_parts(image):
    m = re.fullmatch(r'(ghcr\.io/[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9._-]*):(v\d+\.\d+\.\d+)', image)
    if not m:
        raise SetupError('Use a versioned GHCR image, such as ghcr.io/owner/repo:v0.2.0.')
    return m[1], m[2]


def pull_pinned(image):
    repository, _ = image_parts(image)
    print('Downloading the released image; this does not start a container...')
    run(['docker', 'pull', image], capture=False)
    digests = json.loads(run(['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', image]))
    for digest in digests or []:
        if re.fullmatch(re.escape(repository) + r'@sha256:[a-f0-9]{64}', digest):
            return digest
    raise SetupError('Could not resolve the downloaded image to its immutable digest.')


def compose(site, pinned):
    storage = site['storage']
    env = {'DRY_RUN': 'true', 'PROVISION_URL': site['provision_url'],
           'VOICE_IP': site['voice_ip'], 'VOICE_CIDR': site['voice_cidr']}
    common = {'image': pinned, 'restart': 'unless-stopped', 'user': '10001:10001',
              'read_only': True, 'cap_drop': ['ALL'], 'security_opt': ['no-new-privileges:true'],
              'tmpfs': ['/tmp:size=16m,mode=1777'], 'mem_limit': '192m', 'cpus': 0.5,
              'pids_limit': 64, 'logging': {'driver': 'json-file', 'options': {'max-size': '5m', 'max-file': '3'}}}
    def mount(source, target, ro=False):
        return {'type': 'bind', 'source': source, 'target': target, 'read_only': ro,
                'bind': {'create_host_path': False}}
    shared = [mount(storage + '/data', '/data'), mount(storage + '/settings', '/settings', True),
              mount(site['config_root'], '/config', True)]
    web = dict(common, environment=dict(env, ALLOW_SYMLINK_WRITES='false', UNIFI_ALLOW_POWER_CYCLE='false', PUBLIC_ORIGIN=site['origin']),
               volumes=shared + [mount(storage + '/secrets', '/secrets', True)],
               networks={'management': {'aliases': ['yealink-pnp-manager-web']}},
               healthcheck={'test': ['CMD', 'python', '-c',
                   "import os,urllib.request; from urllib.parse import urlsplit; r=urllib.request.Request('http://127.0.0.1:8080/healthz',headers={'Host':urlsplit(os.environ['PUBLIC_ORIGIN']).netloc}); urllib.request.urlopen(r,timeout=3)"],
                   'interval': '10s', 'timeout': '5s', 'retries': 6})
    listener = dict(common, command=['python', '-m', 'phone_manager.sip'], environment=env,
                    volumes=shared, networks={'voice': {'ipv4_address': site['voice_ip']}},
                    healthcheck={'test': ['CMD', 'python', '-c',
                        "import sqlite3,time; c=sqlite3.connect('file:/data/inventory.sqlite3?mode=ro',uri=True); r=c.execute('SELECT beat FROM health WHERE id=1').fetchone(); assert r and time.time()-r[0]<15"],
                        'interval': '10s', 'timeout': '5s', 'retries': 6})
    return {'name': PROJECT, 'services': {'phone-manager': web, 'phone-listener': listener},
            'networks': {'voice': {'external': True, 'name': site['voice_network']},
                         'management': {'external': True, 'name': site['management_network']}}}


def caddy_block(site):
    # All interpolated values are validated before this function is called.
    tls = '    tls internal\n' if site['tls'] == 'internal' else ''
    return ('# BEGIN yealink-pnp-manager managed site\n' + urlsplit(site['origin']).hostname + ' {\n' + tls +
            '    @outside not remote_ip ' + ' '.join(site['admin_cidrs']) + '\n' +
            '    respond @outside "Forbidden" 403\n' +
            '    header Strict-Transport-Security "max-age=31536000"\n' +
            '    reverse_proxy yealink-pnp-manager-web:8080\n}\n' +
            '# END yealink-pnp-manager managed site\n')


def write_new(path, content, mode=0o600, owner=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, 'w') as f:
        f.write(content)
    if owner is not None:
        os.chown(path, owner, owner)


def save_json(path, data):
    # Only generated application files, never Caddy bind mounts or phone configs.
    temp = path.with_name(path.name + '.tmp-' + secrets.token_hex(6))
    write_new(temp, json.dumps(data, indent=2) + '\n')
    os.replace(temp, path)


def prompt_password():
    while True:
        password = getpass.getpass('Choose an admin password (8–256 characters): ')
        if len(password) < 8:
            print('Please use at least 8 characters. A longer, unique passphrase is recommended. Try again.')
            continue
        if len(password) > 256:
            print('Please use no more than 256 characters. Try again.')
            continue
        if password != getpass.getpass('Repeat password: '):
            print('Passwords did not match. Please try again.')
            continue
        return password


def prepare_storage(site):
    root = Path(site['storage'])
    root.mkdir(parents=True, exist_ok=True, mode=0o750)
    for name, mode, uid in [('data', 0o750, 10001), ('secrets', 0o700, 10001), ('settings', 0o755, 0)]:
        p = root / name
        if p.is_symlink():
            raise SetupError('Runtime directories must not be symlinks.')
        if not p.exists():
            p.mkdir(mode=mode)
            os.chown(p, uid, uid)
        elif uid == 10001 and p.stat().st_uid != uid:
            raise SetupError('Existing data/secrets ownership needs local review; setup will not recursively change it.')
    profile_file = root / 'settings/profiles.json'
    if profile_file.is_symlink():
        raise SetupError('Profile map must not be a symlink.')
    if profile_file.exists():
        if json.loads(profile_file.read_text()) != site['profiles']:
            raise SetupError('Existing profile map changed during setup; no overwrite performed.')
    else:
        write_new(profile_file, json.dumps(site['profiles'], indent=2) + '\n', 0o644)
    auth = root / 'secrets/auth.json'
    if auth.is_symlink():
        raise SetupError('Credential file must not be a symlink.')
    if auth.exists():
        value = json.loads(auth.read_text())
        if (auth.stat().st_uid != 10001 or auth.stat().st_mode & 0o077 or
                not value.get('password_hash', '').startswith('pbkdf2:sha256:') or
                len(value.get('session_key', '')) < 64):
            raise SetupError('Existing credential format/permissions need local review; not overwritten.')
        print('Reusing existing administrator credentials.')
    else:
        password = prompt_password()
        salt = secrets.token_hex(16)
        hashed = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 1000000).hex()
        value = {'username': 'admin', 'password_hash': 'pbkdf2:sha256:1000000$' + salt + '$' + hashed,
                 'session_key': secrets.token_hex(48)}
        write_new(auth, json.dumps(value), owner=10001)


def preflight(site, image):
    # No network, no listener, no config reads; verify access as the runtime UID.
    code = """import os,tempfile,json,pathlib
root=pathlib.Path('/config')
assert os.access(root,os.R_OK|os.X_OK), 'configuration directory access'
for target in json.loads(pathlib.Path('/settings/profiles.json').read_text()).values():
 p=(root/target).resolve(strict=True); p.relative_to(root); assert p.is_file()
with tempfile.TemporaryFile(dir='/data'): pass
"""
    run(['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
         '--security-opt', 'no-new-privileges:true', '--user', '10001:10001',
         '--mount', 'type=bind,src=' + site['config_root'] + ',dst=/config,readonly',
         '--mount', 'type=bind,src=' + site['storage'] + '/settings,dst=/settings,readonly',
         '--mount', 'type=bind,src=' + site['storage'] + '/data,dst=/data', image, 'python', '-c', code])


def edit_caddy(site, folder):
    block = caddy_block(site)
    target = Path(site['caddyfile'])
    if target.is_symlink() or not target.is_file():
        raise SetupError('Caddyfile must be an existing regular file, not a symlink.')
    original = target.read_text()
    if block in original:
        return  # idempotent retry after a partially completed installation
    if '# BEGIN yealink-pnp-manager managed site' in original or urlsplit(site['origin']).hostname in original:
        raise SetupError('Management hostname or a different managed block already exists in Caddyfile; review manually.')
    backups = folder / 'backups'
    backups.mkdir(mode=0o700, exist_ok=True)
    write_new(backups / ('Caddyfile-' + timestamp()), original)
    try:
        # Keep the existing inode so a file bind-mount sees the change.
        with target.open('r+') as f:
            f.write(original.rstrip() + '\n\n' + block)
            f.truncate()
        run(['docker', 'exec', site['caddy_container'], 'caddy', 'validate', '--config', '/etc/caddy/Caddyfile'])
        run(['docker', 'exec', site['caddy_container'], 'caddy', 'reload', '--config', '/etc/caddy/Caddyfile'])
    except Exception:
        with target.open('r+') as f:
            f.write(original)
            f.truncate()
        try:
            run(['docker', 'exec', site['caddy_container'], 'caddy', 'reload', '--config', '/etc/caddy/Caddyfile'])
        except SetupError:
            print('Original file restored, but its reload failed. Check Caddy before continuing.')
        raise


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + secrets.token_hex(3)


def print_summary(site, image, folder, owner, digest=None, status=None):
    """Explicit non-secret fields only; never dump settings or credential files."""
    print('  Image release: ' + image)
    if digest:
        print('  Pinned image: ' + digest)
    print('  Deployment owner: ' + ('Portainer' if owner == 'portainer' else 'Docker Compose'))
    if status:
        print('  Recorded setup status (not live health): ' + status)
    print('  Installer files: ' + str(folder))
    print('  Private runtime storage: ' + site['storage'])
    print('  Existing config directory: ' + site['config_root'])
    print('  Existing provisioning URL: ' + validate_url(site['provision_url']))
    print('  Voice macvlan network: ' + site['voice_network'])
    print('  Reserved listener IP: ' + site['voice_ip'])
    print('  Voice subnet CIDR: ' + site['voice_cidr'])
    print('  Existing Caddy container: ' + site['caddy_container'])
    print('  Existing Caddy bridge: ' + site['management_network'])
    print('  Caddyfile on host: ' + (site.get('caddyfile') or 'not detected; manual integration'))
    print('  Management URL: ' + validate_url(site['origin'], management=True))
    print('  Allowed administrator LAN/VPN CIDRs: ' + ' '.join(site['admin_cidrs']))
    print('  Management TLS: ' + site['tls'])
    automatic = site.get('automatic_caddy')
    print('  Selected Caddy integration: ' + ('backed-up append, validate and reload' if automatic is True else
          'manual snippet' if automatic is False else 'not recorded by the older installer'))
    print('  Approved profile targets (filenames only):')
    for name, target in sorted(site['profiles'].items()):
        print('    ' + name + ' -> ' + target)
    print('  Initial setup mode: PASSIVE; read-only phone configs; no device armed by setup.')
    print('  Credentials: private; passwords, hashes and signing keys are not displayed.')


def show_settings(folder):
    record = json.loads((folder / 'installation.json').read_text())
    print('\nSaved setup choices:')
    print_summary(record['site'], record['image'], folder, record['owner'],
                  digest=record.get('digest'), status=record.get('status'))


def docker_check():
    if os.geteuid() != 0 or platform.system() != 'Linux':
        raise SetupError('Run this installer with sudo on the Linux Docker host, not your workstation.')
    run(['docker', 'info', '--format', '{{.OSType}}'])
    run(['docker', 'compose', 'version'])


def start(folder):
    record = json.loads((folder / 'installation.json').read_text())
    if record['owner'] != 'compose' or record['status'] == 'update_failed':
        raise SetupError('Use Portainer for its own stack, or resolve the failed update before starting.')
    run(['docker', 'compose', '-f', folder / 'compose.json', 'up', '-d', '--wait', '--wait-timeout', '90'], capture=False)
    record['status'] = 'started'
    save_json(folder / 'installation.json', record)


def install(args):
    folder = Path(args.directory).resolve()
    if (folder / 'installation.json').exists():
        print('Already configured. No files changed.')
        show_settings(folder)
        return
    if not sys.stdin.isatty():
        raise SetupError('Run setup in an interactive terminal; do not pipe passwords or script input.')
    image_parts(args.image)
    for service in ('phone-manager', 'phone-listener'):
        if run(['docker', 'ps', '--filter', 'label=com.docker.compose.service=' + service, '--format', '{{.Names}}']):
            raise SetupError('An existing manager service is running. Stop its stack before importing its storage; do not run two managers.')
    voice_name = ask('Existing voice macvlan network', 'voice_macvlan')
    voice = json.loads(run(['docker', 'network', 'inspect', voice_name]))[0]
    if voice['Driver'] != 'macvlan':
        raise SetupError('The voice network must be an existing macvlan network.')
    ipv4 = [x for x in voice['IPAM']['Config'] if ipaddress.ip_network(x['Subnet']).version == 4]
    if len(ipv4) != 1:
        raise SetupError('Setup requires one IPv4 subnet on the existing voice network.')
    cidr = ipv4[0]['Subnet']
    ip_range = ipv4[0].get('IPRange')
    default_ip = str(ipaddress.ip_network(ip_range).network_address) if ip_range and ipaddress.ip_network(ip_range).prefixlen == 32 else None
    ip, cidr = validate_voice(ask('Reserved listener IP (must already be free)', default_ip), cidr)
    if any(v.get('IPv4Address', '').split('/')[0] == ip for v in voice.get('Containers', {}).values()):
        raise SetupError('That voice IP is occupied by a Docker container. Stop the old test/manager first.')
    provision = validate_url(ask('Existing provisioning URL (trailing / optional)'))
    config = Path(ask('Existing Yealink config directory', '/portainer/Files/AppData/Config/Caddy/Yealink')).resolve(strict=True)
    if not config.is_dir():
        raise SetupError('Configuration directory does not exist.')
    storage = Path(ask('Private runtime storage', '/portainer/Files/AppData/PhoneManager')).resolve()
    repo = Path(__file__).resolve().parent.parent
    for location in (storage, folder):
        if (location == Path('/') or location == config or config in location.parents
                or location == repo or repo in location.parents):
            raise SetupError('Runtime/install storage must be outside the configuration directory and source checkout.')
    existing_profiles = storage / 'settings/profiles.json'
    if existing_profiles.exists():
        profiles = json.loads(existing_profiles.read_text())
        print('Reusing the existing profile map.')
    else:
        candidates = sorted(p.name for p in config.glob('*.cfg') if p.is_file() and
                            not re.fullmatch(r'(?:[0-9a-fA-F]{12}|y[0-9]+)\.cfg', p.name))
        print('Available named .cfg files (contents are not read): ' + ', '.join(candidates))
        profiles = {name: ask(name + ' profile filename', next((x for x in candidates if token in x.lower()), None))
                    for name, token in [('staff', 'staff'), ('common-area', 'common')]}
    if not isinstance(profiles, dict) or not profiles:
        raise SetupError('Profile map must be a nonempty JSON object.')
    for name, path in profiles.items():
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', name):
            raise SetupError('Profile names must be short lowercase identifiers.')
        validate_profile(config, path)
    caddy = ask('Running Caddy container name', 'caddy')
    caddy_networks = json.loads(run(['docker', 'inspect', '--format', '{{json .NetworkSettings.Networks}}', caddy]))
    bridges = []
    for name in caddy_networks:
        network = json.loads(run(['docker', 'network', 'inspect', name]))[0]
        if network['Driver'] == 'bridge' and name != 'bridge':
            bridges.append(name)
    bridge = choose('Existing Caddy bridge', bridges)
    origin = validate_url(ask('New HTTPS management URL (trailing / optional)'), management=True)
    allowed = [str(ipaddress.ip_network(x)) for x in ask('Allowed administrator LAN/VPN CIDRs (space separated)').split()]
    if not allowed or any(ipaddress.ip_network(x).prefixlen == 0 for x in allowed):
        raise SetupError('Use explicit administrator networks, not an unrestricted default route.')
    tls = choose('Management TLS', ['internal', 'automatic-public-certificate'])
    mounts = json.loads(run(['docker', 'inspect', '--format', '{{json .Mounts}}', caddy]))
    hostfile = None
    for mount in mounts:
        if mount['Type'] == 'bind' and mount.get('RW'):
            if mount['Destination'] == '/etc/caddy/Caddyfile':
                hostfile = mount['Source']
            elif mount['Destination'] == '/etc/caddy' and hostfile is None:
                hostfile = str(Path(mount['Source']) / 'Caddyfile')
    automatic_caddy = False
    if hostfile:
        automatic_caddy = ask('Back up, append management site, validate and reload Caddy?', 'yes').lower() == 'yes'
    site = dict(storage=str(storage), config_root=str(config), profiles=profiles, voice_network=voice_name,
                voice_ip=ip, voice_cidr=cidr, provision_url=provision, management_network=bridge,
                origin=origin, admin_cidrs=allowed, tls=tls, caddy_container=caddy, caddyfile=hostfile,
                automatic_caddy=automatic_caddy)
    # Docker --mount's comma syntax cannot safely represent these paths.
    if any(',' in x or '\n' in x or '$' in x for x in (str(storage), str(config), str(folder), provision)):
        raise SetupError('Paths/URL must not contain comma, newline or dollar characters.')
    print('\nProposed setup:')
    print_summary(site, args.image, folder, 'portainer' if args.prepare_only else 'compose')
    if ask('Apply this setup?', 'no').lower() != 'yes':
        print('No changes made.')
        return
    pinned = pull_pinned(args.image)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    if (storage / 'data/inventory.sqlite3').exists():
        backup = folder / 'backups' / ('import-' + timestamp())
        backup.mkdir(parents=True, mode=0o700)
        shutil.copytree(storage / 'data', backup / 'data', symlinks=True)
        write_new(backup / 'backup-complete', 'Database directory copy completed.\n')
        print('Existing manager database backed up privately before import.')
    prepare_storage(site)
    try:
        preflight(site, pinned)
    except SetupError:
        raise SetupError('Runtime UID 10001 cannot access the approved directories, or a profile resolves outside the container mount. Review directory traversal ACLs/relative links; no existing phone files were changed.') from None
    manifest = compose(site, pinned)
    save_json(folder / 'compose.json', manifest)
    # Compose JSON is YAML-compatible and can be pasted in Portainer's editor.
    save_json(folder / 'portainer-stack.json', manifest)
    snippet = folder / 'Caddyfile.management'
    if not snippet.exists():
        write_new(snippet, caddy_block(site))
    run(['docker', 'compose', '-f', folder / 'compose.json', 'config', '--quiet'])
    if automatic_caddy:
        edit_caddy(site, folder)
    source = Path(__file__).resolve()
    shutil.copyfile(source, folder / 'manager.py')
    os.chmod(folder / 'manager.py', 0o700)
    # Record prepared state before startup so failures are inspectable/resumable.
    record = {'site': site, 'image': args.image, 'digest': pinned,
              'owner': 'portainer' if args.prepare_only else 'compose', 'status': 'prepared'}
    save_json(folder / 'installation.json', record)
    if not args.prepare_only:
        run(['docker', 'compose', '-f', folder / 'compose.json', 'up', '-d', '--wait', '--wait-timeout', '90'], capture=False)
        record['status'] = 'started'
        save_json(folder / 'installation.json', record)
    print('\nSetup files are ready in ' + str(folder))
    print_summary(site, args.image, folder, record['owner'], digest=pinned, status=record['status'])
    print('Management URL: ' + origin + ' | username: admin')
    if args.prepare_only:
        print('Paste portainer-stack.json into Portainer > Stacks > Add stack; deploy once. No CLI stack was started.')
    if not automatic_caddy:
        print('Install Caddyfile.management into your existing Caddy configuration and validate/reload it.')
    print('Create the management DNS record pointing to Caddy; trust its CA if you selected internal TLS.')
    print('Phone configs and model/MAC symlinks were not moved or modified. No DHCP or reboot changes.')


def update(args):
    folder = Path(args.directory).resolve()
    record = json.loads((folder / 'installation.json').read_text())
    if record['owner'] != 'compose':
        raise SetupError('Portainer owns this stack. Update its image digest there; do not run a second Compose stack.')
    if not re.fullmatch(r'v\d+\.\d+\.\d+', args.version or ''):
        raise SetupError('Specify a release, for example: update v0.2.1')
    repository, _ = image_parts(record['image'])
    image = repository + ':' + args.version
    pinned = pull_pinned(image)
    if pinned == record['digest'] and record['status'] == 'started':
        print('That image is already installed; no changes made.')
        return
    if record['status'] == 'update_failed':
        raise SetupError('Resolve the prior failed update and its backup before updating again.')
    print('This stops this manager, backs up its local database, updates the image and restarts PASSIVE.')
    print('The existing provisioning site and phone files are not changed. Read the target release notes first.')
    if ask('Proceed?', 'no').lower() != 'yes':
        return
    manifest_path = folder / 'compose.json'
    backup = folder / 'backups' / ('update-' + timestamp())
    backup.mkdir(parents=True, mode=0o700)
    manifest = json.loads(manifest_path.read_text())
    save_json(backup / 'compose.json', manifest)
    save_json(backup / 'installation.json', record)
    run(['docker', 'compose', '-f', manifest_path, 'stop'], capture=False)
    try:
        shutil.copytree(Path(record['site']['storage']) / 'data', backup / 'data', symlinks=True)
        write_new(backup / 'backup-complete', 'Database and deployment snapshot completed before image startup.\n')
        for service in manifest['services'].values():
            service['image'] = pinned
            service['environment']['DRY_RUN'] = 'true'
            if 'UNIFI_ALLOW_POWER_CYCLE' in service['environment']:
                service['environment']['UNIFI_ALLOW_POWER_CYCLE'] = 'false'
            if 'ALLOW_SYMLINK_WRITES' in service['environment']:
                service['environment']['ALLOW_SYMLINK_WRITES'] = 'false'
            for mount in service['volumes']:
                if mount['target'] == '/config':
                    mount['read_only'] = True
        save_json(manifest_path, manifest)
        run(['docker', 'compose', '-f', manifest_path, 'config', '--quiet'])
        run(['docker', 'compose', '-f', manifest_path, 'up', '-d', '--wait', '--wait-timeout', '90'], capture=False)
    except Exception:
        try:
            run(['docker', 'compose', '-f', manifest_path, 'stop'])
        finally:
            record['status'] = 'update_failed'
            save_json(folder / 'installation.json', record)
        raise SetupError('Update failed. Manager stop was requested; inspect its status. Private backup directory: ' + str(backup) +
                         '. Only restore a snapshot with a backup-complete marker. Do not start the old image on a possibly migrated database.') from None
    record.update(image=image, digest=pinned, status='started')
    save_json(folder / 'installation.json', record)
    save_json(folder / 'portainer-stack.json', manifest)
    print('Update healthy, passive mode active. Backup: ' + str(backup))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['install', 'update', 'start', 'status', 'show'], nargs='?', default='install')
    p.add_argument('version', nargs='?')
    p.add_argument('--image', default=DEFAULT_IMAGE)
    p.add_argument('--directory', default=str(DEFAULT_INSTALL))
    p.add_argument('--prepare-only', action='store_true')
    args = p.parse_args()
    try:
        if args.command == 'show':
            show_settings(Path(args.directory).resolve())
            return 0
        docker_check()
        if args.command == 'install':
            install(args)
        elif args.command == 'update':
            update(args)
        elif args.command == 'start':
            start(Path(args.directory).resolve())
        else:
            run(['docker', 'compose', '-f', Path(args.directory) / 'compose.json', 'ps'], capture=False)
    except (SetupError, ValueError, OSError, KeyError) as e:
        print('Setup stopped: ' + (str(e) if isinstance(e, SetupError) else 'Invalid or inaccessible local settings; review locally.'), file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print('\nStopped. Existing phone configuration files were not rewritten.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
