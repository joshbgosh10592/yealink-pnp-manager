"""CI: real Caddy file logging -> read-only mount -> non-root SQLite import."""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid


def run(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout


def main():
    suffix = uuid.uuid4().hex[:10]
    volume, container = 'phone-access-' + suffix, 'phone-caddy-' + suffix
    run('volume', 'create', volume)
    try:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            root.chmod(0o755)
            (root / '020000000001.cfg').write_text('fixture configuration body - never import')
            snippet = Path('deploy/caddy-phone-access.caddy').read_text()
            (root / 'Caddyfile').write_text('http://provisioning.example.invalid:8080 {\n'
                'root * /fixture\nrespond /__ready "ready"\n'
                'redir /redirect.cfg /020000000001.cfg 302\nfile_server\n' + snippet + '\n}\n')
            run('run', '-d', '--name', container, '-p', '127.0.0.1::8080',
                '-v', volume + ':/var/log/phone-provisioning', '-v', str(root) + ':/fixture:ro',
                'caddy:2', 'caddy', 'run', '--config', '/fixture/Caddyfile', '--adapter', 'caddyfile')
            port = run('port', container, '8080/tcp').strip().rsplit(':', 1)[1]
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs):
                    return None
            opener = urllib.request.build_opener(NoRedirect)
            def request(path, method='GET', extra=None):
                headers = {'Host': 'provisioning.example.invalid:8080',
                           'Authorization': 'Bearer fixture-private-header',
                           'Cookie': 'fixture-private-cookie'}
                headers.update(extra or {})
                req = urllib.request.Request('http://127.0.0.1:' + port + path,
                                             headers=headers, method=method)
                try:
                    return opener.open(req, timeout=2)
                except urllib.error.HTTPError as e:
                    return e
            for i in range(30):
                try:
                    with request('/__ready') as r:
                        assert r.status == 200
                    break
                except (OSError, AssertionError):
                    if i == 29:
                        raise
                    time.sleep(1)
            with request('/020000000001.cfg?password=fixture-private-query') as r:
                assert r.status == 200
                etag = r.headers['ETag']
                r.read()
            with request('/missing.cfg') as r:
                assert r.status == 404
            with request('/020000000001.cfg', 'HEAD') as r:
                assert r.status == 200
            with request('/redirect.cfg') as r:
                assert r.status == 302
            with request('/020000000001.cfg', extra={'If-None-Match': etag}) as r:
                assert r.status == 304
            run('stop', container)
            script = '''from pathlib import Path
import os
from phone_manager.core import Manager
from phone_manager.access_log import AccessLog
assert os.getuid() == 10001
raw = Path('/provision-logs/access.log').read_text()
for secret in ('fixture-private-header', 'fixture-private-cookie', 'fixture-private-query', 'fixture configuration body'):
 assert secret not in raw
m = Manager('/tmp/data', '/tmp', {'staff': 'staff.cfg'})
reader = AccessLog(m, '/provision-logs', 'http://provisioning.example.invalid:8080/')
r = reader.sync()
assert r['state'] == 'ready' and r['added'] == 5, r
assert reader.sync()['added'] == 0
with m.connect() as c:
 rows = c.execute('SELECT method,status,path FROM http_requests ORDER BY audit_id').fetchall()
 assert [r['status'] for r in rows] == [200,404,200,302,304], [tuple(r) for r in rows]
 assert rows[2]['method'] == 'HEAD'
 assert rows[0]['path'] == '/020000000001.cfg'
print('Real Caddy metadata log and non-root read-only import passed.')
'''
            print(run('run', '--rm', '--read-only', '--tmpfs', '/tmp:size=16m,mode=1777',
                      '--cap-drop', 'ALL', '-v', volume + ':/provision-logs:ro',
                      'phone-manager:test', 'python', '-c', script).strip())
    finally:
        subprocess.run(['docker', 'rm', '-f', container], capture_output=True)
        subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True)


if __name__ == '__main__':
    main()
