"""CI: the actual SIP listener supervises HTTP, with direct and ordinary proxy access."""
from pathlib import Path
import subprocess
import tempfile
import uuid


def run(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout


def main():
    suffix = uuid.uuid4().hex[:10]
    network, volume = 'phone-net-' + suffix, 'phone-data-' + suffix
    listener, proxy = 'phone-listener-' + suffix, 'phone-proxy-' + suffix
    run('network', 'create', '--subnet', '192.0.2.0/24', network)
    run('volume', 'create', volume)
    try:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            root.chmod(0o755)
            (root / 'staff.cfg').write_text('fixture-phone-body')
            (root / '020000000001.cfg').symlink_to('staff.cfg')
            (root / 'Caddyfile').write_text('http://provisioning.example.invalid:8080 {\n @unauthorized not remote_ip 192.0.2.204/32\n respond @unauthorized 403\n reverse_proxy files:8080\n}\n')
            env = {'PROVISION_URL': 'http://provisioning.example.invalid:8080/',
                   'VOICE_IP': '192.0.2.5', 'VOICE_CIDR': '192.0.2.0/24',
                   'PROFILES_JSON': '{"staff":"staff.cfg"}', 'DRY_RUN': 'true',
                   'PROVISION_HTTP_ENABLED': 'true', 'PROVISION_HTTP_TRUSTED_PROXIES': proxy,
                   'PROVISION_HTTP_ALLOWED_CIDRS': '192.0.2.204/32'}
            args = ['run', '-d', '--name', listener, '--network', network, '--network-alias', 'files',
                    '--ip', '192.0.2.5', '--read-only', '--cap-drop', 'ALL',
                    '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:size=16m,mode=1777',
                    '-v', volume + ':/data', '-v', str(root) + ':/config:ro']
            for k, v in env.items():
                args += ['-e', k + '=' + v]
            run(*args, 'phone-manager:test', 'python', '-m', 'phone_manager.sip')
            run('run', '-d', '--name', proxy, '--network', network, '--ip', '192.0.2.10',
                '-v', str(root) + ':/fixture:ro', 'caddy:2', 'caddy', 'run',
                '--config', '/fixture/Caddyfile', '--adapter', 'caddyfile')
            script = '''import urllib.request,urllib.error,time
for address in ('192.0.2.5','192.0.2.10'):
 for i in range(40):
  try:
   req=urllib.request.Request('http://'+address+':8080/020000000001.cfg?password=not-for-audit',headers={'Host':'provisioning.example.invalid:8080','X-Forwarded-For':'198.51.100.77'})
   with urllib.request.urlopen(req,timeout=2) as r:
    assert r.status==200 and r.read()==b'fixture-phone-body'
   break
  except (OSError,AssertionError):
   if i==39: raise
   time.sleep(1)
 with urllib.request.urlopen(urllib.request.Request('http://'+address+':8080/020000000001.cfg',method='HEAD',headers={'Host':'provisioning.example.invalid:8080'})) as r:
  assert r.status==200 and r.read()==b''
 try:
  urllib.request.urlopen(urllib.request.Request('http://'+address+':8080/missing.cfg',headers={'Host':'provisioning.example.invalid:8080'}))
  raise AssertionError('Expected 404')
 except urllib.error.HTTPError as e:
  assert e.code==404
print('Direct IP and ordinary Caddy reverse proxy served expected responses.')
'''
            print(run('run', '--rm', '--network', network, '--ip', '192.0.2.204',
                      'phone-manager:test', 'python', '-c', script).strip())
            check = '''import sqlite3,time,os
assert os.getuid()==10001
c=sqlite3.connect('/data/inventory.sqlite3')
for i in range(20):
 rows=c.execute('SELECT ip,method,status,bytes,target,delivery FROM http_requests ORDER BY audit_id').fetchall()
 if len(rows)>=6 and all(r[5]=='complete' for r in rows): break
 time.sleep(.1)
assert len(rows)>=6,rows
assert all(r[0]=='192.0.2.204' for r in rows),rows
assert sum(r[2]==404 for r in rows)==2,rows
assert sum(r[1]=='HEAD' and r[3]==0 for r in rows)==2,rows
assert all(r[4]=='staff.cfg' for r in rows if r[2]==200),rows
assert all(r[5]=='complete' for r in rows),rows
assert c.execute('SELECT count(*) FROM attempts').fetchone()[0]==0
assert c.execute('SELECT enabled FROM provision_http_health').fetchone()[0]==1
dump='\\n'.join(c.iterdump())
assert 'fixture-phone-body' not in dump and 'not-for-audit' not in dump
print('Non-root listener supervision and direct SQLite audit passed.')
'''
            print(run('exec', listener, 'python', '-c', check).strip())
            run('rm', '-f', listener)
            args[args.index('PROVISION_HTTP_ALLOWED_CIDRS=192.0.2.204/32')] = 'PROVISION_HTTP_PROXY_ONLY=true'
            run(*args, 'phone-manager:test', 'python', '-m', 'phone_manager.sip')
            verify = """import urllib.request,urllib.error,time,sys
for host, expected in [('192.0.2.5',403), ('192.0.2.10',int(sys.argv[1]))]:
 for i in range(30):
  try:
   req=urllib.request.Request('http://'+host+':8080/020000000001.cfg',headers={'Host':'provisioning.example.invalid:8080','X-Forwarded-For':'192.0.2.204'})
   with urllib.request.urlopen(req,timeout=2) as r:
    status=r.status
  except urllib.error.HTTPError as e:
   status=e.code
  except OSError:
   status=0
  if status not in (0,502,503): break
  time.sleep(1)
 assert status==expected,(host,status,expected)
"""
            for ip, expected in [('192.0.2.204', '200'), ('192.0.2.205', '403')]:
                run('run', '--rm', '--network', network, '--ip', ip,
                    'phone-manager:test', 'python', '-c', verify, expected)
    finally:
        subprocess.run(['docker', 'rm', '-f', proxy, listener], capture_output=True)
        subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True)
        subprocess.run(['docker', 'network', 'rm', network], capture_output=True)


if __name__ == '__main__':
    main()
