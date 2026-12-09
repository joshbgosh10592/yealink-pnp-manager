"""Optional real-browser regression check using temporary local HTTPS servers.

Requires Node, Playwright and a Chromium installation. Does not use real phones,
credentials, or external servers. Run from the repository root; see --help.
"""
import argparse
import json
import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import threading
from wsgiref.simple_server import make_server, WSGIRequestHandler
from phone_manager.core import Manager
from phone_manager.web import create_app
from werkzeug.security import generate_password_hash


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', default='node')
    parser.add_argument('--playwright', default='playwright')
    parser.add_argument('--browser', default='')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / 'config').mkdir()
        (root / 'profiles.json').write_text('{"staff":"staff.cfg"}')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(root / 'key.pem'), '-out', str(root / 'cert.pem'),
                        '-days', '1', '-subj', '/CN=localhost'], check=True, capture_output=True)
        credentials = {'username':'admin', 'password_hash':generate_password_hash('browser-fixture-only', method='pbkdf2:sha256:1000'), 'session_key':'a'*96}
        servers, cases = [], []
        try:
            for old_policy in (True, False):
                manager = Manager(root / ('old' if old_policy else 'fixed'), root / 'config', root / 'profiles.json')
                server = make_server('127.0.0.1', 0, None, handler_class=QuietHandler)
                origin = 'https://localhost:' + str(server.server_port)
                app = create_app(manager, credentials, origin)
                def wrap(app, override):
                    def wrapped(env, start_response):
                        def start(status, headers, exc_info=None):
                            if override:
                                headers = [(k, 'no-referrer' if k.lower() == 'referrer-policy' else v) for k, v in headers]
                            return start_response(status, headers, exc_info)
                        return app(env, start)
                    return wrapped
                server.set_app(wrap(app, old_policy))
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(root / 'cert.pem', root / 'key.pem')
                server.socket = ctx.wrap_socket(server.socket, server_side=True)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                servers.append(server)
                cases.append({'origin':origin, 'expected':403 if old_policy else 302, 'label':'old policy' if old_policy else 'fixed policy'})
            script = r'''
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
(async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.BROWSER_PATH ? {executablePath:process.env.BROWSER_PATH} : {})});
  try {
    for (const test of JSON.parse(process.env.TEST_CASES)) {
      const context = await browser.newContext({ignoreHTTPSErrors:true});
      try {
        const page = await context.newPage();
        await page.goto(test.origin + '/login');
        await page.locator('[name=username]').fill('admin');
        await page.locator('[name=password]').fill('browser-fixture-only');
        const replyPromise = page.waitForResponse(r => r.request().method()==='POST' && r.url()===test.origin+'/login');
        await page.getByRole('button', {name:'Sign in'}).click();
        const reply = await replyPromise;
        if (reply.status() !== test.expected) throw new Error(test.label + ': unexpected status ' + reply.status());
        if (test.expected === 302) await page.locator('#devices').waitFor();
        console.log(JSON.stringify({case:test.label, status:reply.status(), dashboard:test.expected===302, origin:reply.request().headers()['origin']}));
      } finally { await context.close(); }
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e.message);process.exitCode=1;});
'''
            env = dict(os.environ, PLAYWRIGHT_MODULE=args.playwright, BROWSER_PATH=args.browser, TEST_CASES=json.dumps(cases))
            subprocess.run([args.node, '-e', script], env=env, check=True, timeout=90)
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    main()
