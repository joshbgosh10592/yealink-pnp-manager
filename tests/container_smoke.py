"""Run in GitHub CI: non-root first start, shared volume and real image login."""
import json
import subprocess
import time
import uuid


def run(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout


def main():
    suffix = uuid.uuid4().hex[:10]
    volume, container = 'phone-smoke-' + suffix, 'phone-web-' + suffix
    run('volume', 'create', volume)
    try:
        env = {'PROVISION_URL':'http://provisioning.example.invalid/', 'VOICE_IP':'192.0.2.5',
               'VOICE_CIDR':'192.0.2.0/24','PROFILES_JSON':'{"staff":"staff.cfg"}',
               'CONFIG_DIR':'/tmp','PUBLIC_ORIGIN':'https://phones.example.test',
               'ADMIN_PASSWORD':'smoke-test-only-password'}
        args = ['run','-d','--name',container,'--read-only','--tmpfs','/tmp',
                '--cap-drop','ALL','-v',volume+':/data']
        for k,v in env.items():
            args += ['-e', k+'='+v]
        run(*args, 'phone-manager:test')
        script = '''import urllib.request,urllib.parse,urllib.error,time,re
opener=urllib.request.build_opener()
for i in range(30):
 try:
  r=opener.open(urllib.request.Request('http://127.0.0.1:8080/login',headers={'Host':'phones.example.test'}),timeout=2)
  page=r.read().decode()
  assert r.status==200 and 'csrf' in page
  assert 'Phone Manager v0.0.0-test' in page
  cookie=r.headers['Set-Cookie'].split(';',1)[0]
  break
 except Exception:
  if i==29: raise
  time.sleep(1)
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs): return None
token=re.search('name="csrf" value="([^"]+)"',page)[1]
data=urllib.parse.urlencode({'csrf':token,'username':'admin','password':'smoke-test-only-password'}).encode()
req=urllib.request.Request('http://127.0.0.1:8080/login',data=data,headers={'Host':'phones.example.test','Origin':'https://phones.example.test','Cookie':cookie})
try:
 urllib.request.build_opener(NoRedirect()).open(req)
 raise AssertionError('Expected successful login redirect')
except urllib.error.HTTPError as e:
 assert e.code==302 and e.headers['Location']=='/'
from pathlib import Path
import json,os
assert os.getuid()==10001
p=Path('/data/web-auth.json')
a=json.loads(p.read_text())
assert 'smoke-test-only-password' not in p.read_text()
assert p.stat().st_mode & 0o777 == 0o600
print(a['session_key'])
'''
        first = run('exec',container,'python','-c',script).strip()
        run('restart',container)
        second = run('exec',container,'python','-c',script).strip()
        assert first == second
        run('run','--rm','--read-only','--cap-drop','ALL','-v',volume+':/data',
            'phone-manager:test','python','-c',
            "import sqlite3,os; assert os.getuid()==10001; c=sqlite3.connect('/data/inventory.sqlite3'); c.execute('SELECT count(*) FROM devices').fetchone()")
        print('Container first-start, persistent authentication and shared-volume smoke checks passed.')
    finally:
        subprocess.run(['docker','rm','-f',container], capture_output=True)
        subprocess.run(['docker','volume','rm',volume], capture_output=True)


if __name__ == '__main__':
    main()
