"""Optional read-only provisioning server, run by the SIP listener via Gunicorn."""
import contextlib
from http import HTTPStatus
import ipaddress
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException
from .access_log import AccessLog
from .core import from_env

MAX_FILE = 8 * 1024 * 1024
PATH = re.compile(r'/[A-Za-z0-9_/-][A-Za-z0-9_./-]*\.(?:cfg|boot|xml)', re.IGNORECASE)


def safe_path(path):
    return (len(path) <= 240 and PATH.fullmatch(path) and
            all(p not in ('.', '..', '') and not p.startswith('.') for p in path[1:].split('/')))


def settings():
    enabled = os.environ.get('PROVISION_HTTP_ENABLED', 'false')
    if enabled not in ('true', 'false'):
        raise ValueError('PROVISION_HTTP_ENABLED must be true or false')
    port = int(os.environ.get('PROVISION_HTTP_PORT', '8080'))
    if not 1024 <= port <= 65535:
        raise ValueError('PROVISION_HTTP_PORT must be an unprivileged TCP port')
    bind = str(ipaddress.IPv4Address(os.environ.get('PROVISION_HTTP_BIND', '0.0.0.0')))
    return enabled == 'true', bind, port


class Clients:
    """Only configured proxy peers may supply X-Forwarded-For; use its last hop."""
    def __init__(self):
        mode = os.environ.get('PROVISION_HTTP_PROXY_ONLY', 'false')
        if mode not in ('true', 'false'):
            raise ValueError('PROVISION_HTTP_PROXY_ONLY must be true or false')
        self.proxy_only = mode == 'true'
        if self.proxy_only and os.environ.get('PROVISION_HTTP_ALLOWED_CIDRS', '').strip():
            raise ValueError('Remove PROVISION_HTTP_ALLOWED_CIDRS when delegating client access to the proxy')
        self.allowed = [] if self.proxy_only else [ipaddress.ip_network(s) for s in os.environ.get(
            'PROVISION_HTTP_ALLOWED_CIDRS', os.environ.get('VOICE_CIDR', '')).replace(',', ' ').split()]
        if not self.proxy_only and not self.allowed:
            raise ValueError('Set VOICE_CIDR or PROVISION_HTTP_ALLOWED_CIDRS')
        self.proxies, self.names = [], []
        for value in os.environ.get('PROVISION_HTTP_TRUSTED_PROXIES', '').replace(',', ' ').split():
            try:
                self.proxies.append(ipaddress.ip_network(value))
            except ValueError:
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', value):
                    raise ValueError('Invalid proxy hostname or CIDR') from None
                self.names.append(value)
        if self.proxy_only and (not (self.names or self.proxies) or any(n.num_addresses != 1 for n in self.proxies)):
            raise ValueError('Proxy-only mode requires a trusted proxy hostname or individual address')
        self.cached, self.deadline = set(), 0
        self.lock = threading.Lock()

    def trusted(self, peer):
        if any(peer in n for n in self.proxies):
            return True
        if not self.names:
            return False
        with self.lock:
            if self.proxy_only or time.monotonic() >= self.deadline:
                found = set()
                for name in self.names:
                    try:
                        found.update(ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM))
                    except OSError:
                        pass  # A failed lookup never expands trust or retains stale addresses.
                self.cached, self.deadline = found, time.monotonic() + 30
            return peer in self.cached

    def identify(self, remote, forwarded):
        peer = ipaddress.ip_address(remote)
        if self.trusted(peer):
            try:
                client = ipaddress.ip_address((forwarded or '').rsplit(',', 1)[-1].strip())
            except ValueError:
                return str(peer), False
            if self.proxy_only:
                return str(client), True
        elif self.proxy_only:
            return str(peer), False
        else:
            client = peer  # Ignore spoofed forwarding headers from direct clients.
        return str(client), any(client in n for n in self.allowed)


def read_file(root, relative):
    """Resolve confined links, then open every resolved component without following links."""
    resolved = (root / relative).resolve(strict=True)
    parts = resolved.relative_to(root).parts
    if resolved.suffix.lower() not in ('.cfg', '.boot', '.xml'):
        raise PermissionError()
    with contextlib.ExitStack() as stack:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                raise PermissionError()
            body = f.read(MAX_FILE + 1)
            if len(body) > MAX_FILE:
                raise PermissionError()
    return body, '/'.join(parts)


class AuditDelivery:
    """Persist an intent before WSGI output; finish only after the iterator completes."""
    def __init__(self, app, manager):
        self.app, self.m = app, manager

    def __call__(self, environ, start_response):
        captured = {}
        def capture(status, headers, exc_info=None):
            captured['status'] = int(status.split(' ', 1)[0])
            captured['headers'] = headers
            captured['exc_info'] = exc_info
        response = self.app(environ, capture)
        meta = environ.get('phone.http_audit')
        audit_id = None
        if meta:
            at = time.time()
            try:
                with self.m.connect() as c:
                    matches = c.execute('SELECT mac FROM devices WHERE ip=? AND ABS(seen-?)<=300', (meta['ip'], at)).fetchall()
                    mac = matches[0]['mac'] if len(matches) == 1 else None
                    cur = c.execute('INSERT INTO audit(at,actor,event,mac,profile) VALUES(?,?,?,?,?)',
                                    (at, 'listener_http', 'http_request', mac, meta.get('profile')))
                    audit_id = cur.lastrowid
                    c.execute('''INSERT INTO http_requests(digest,audit_id,ip,method,path,status,bytes,target,delivery)
                                 VALUES(?,?,?,?,?,?,0,?,?)''',
                              ('builtin:' + uuid.uuid4().hex, audit_id, meta['ip'], environ['REQUEST_METHOD'],
                               meta['path'], captured['status'], meta.get('target'), 'pending'))
            except Exception:
                # Do not serve a configuration without its durable audit intent.
                if hasattr(response, 'close'):
                    response.close()
                start_response('503 Service Unavailable', [('Content-Type', 'text/plain'), ('Content-Length', '20')])
                return [b'Audit unavailable.\n\n']
        start_response(str(captured['status']) + ' ' + HTTPStatus(captured['status']).phrase,
                       captured['headers'], captured['exc_info'])
        def stream():
            count, complete = 0, False
            try:
                for chunk in response:
                    count += len(chunk)
                    yield chunk
                complete = True
            finally:
                if hasattr(response, 'close'):
                    response.close()
                if audit_id is not None:
                    try:
                        with self.m.connect() as c:
                            c.execute('UPDATE http_requests SET bytes=?,delivery=? WHERE audit_id=?',
                                      (count, 'complete' if complete else 'interrupted', audit_id))
                    except Exception:
                        pass  # Durable pending row remains completion-unknown, never a false success.
        return stream()


def create_app(manager=None):
    enabled, _, _ = settings()
    if not enabled:
        raise ValueError('Explicitly enable PROVISION_HTTP_ENABLED to serve files')
    m = manager or from_env()
    AccessLog(m)  # Create shared audit schema, including on listener-first deployments.
    clients = Clients()
    prefix = urlsplit(os.environ['PROVISION_URL']).path or '/'
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=0, MAX_FORM_PARTS=0)

    @app.errorhandler(Exception)
    def failure(error):
        return Response('Request unavailable.\n', status=error.code if isinstance(error, HTTPException) else 500,
                        mimetype='text/plain')

    @app.route('/', defaults={'filename': ''}, methods=['GET', 'HEAD'])
    @app.route('/<path:filename>', methods=['GET', 'HEAD'])
    def files(filename):
        path = request.path
        if not safe_path(path) or not path.startswith(prefix):
            return Response('Not found.\n', status=404, mimetype='text/plain')
        try:
            ip, allowed = clients.identify(request.remote_addr, request.headers.get('X-Forwarded-For'))
        except ValueError:
            return Response('Forbidden.\n', status=403, mimetype='text/plain')
        meta = {'ip': ip, 'path': path}
        request.environ['phone.http_audit'] = meta
        if not allowed:
            return Response('Forbidden.\n', status=403, mimetype='text/plain')
        relative = path[len(prefix):]
        try:
            body, target = read_file(m.root, relative)
        except FileNotFoundError:
            return Response('Not found.\n', status=404, mimetype='text/plain')
        except (OSError, ValueError, RuntimeError):
            return Response('File unavailable.\n', status=403, mimetype='text/plain')
        meta['target'] = target
        names = []
        for name, value in m.profiles.items():
            try:
                if (m.root / value).resolve(strict=True) == m.root / target:
                    names.append(name)
            except (OSError, RuntimeError):
                pass
        meta['profile'] = names[0] if len(names) == 1 else None
        # A bounded in-memory snapshot avoids symlink/file changes during transfer.
        # Always send a full response; cached/local phone policy still decides whether to apply it.
        return Response(body, mimetype='application/xml' if path.lower().endswith('.xml') else 'text/plain')

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    app.wsgi_app = AuditDelivery(app.wsgi_app, m)
    return app


class ProvisionProcess:
    def __init__(self, manager):
        self.m, self.child = manager, None
        self.enabled, self.bind, self.port = settings()
        AccessLog(manager)

    def __enter__(self):
        try:
            self.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *args):
        self.close()

    def start(self):
        if self.enabled:
            Clients()  # Validate CIDR/proxy configuration before starting the child.
            self.child = subprocess.Popen([sys.executable, '-m', 'gunicorn', '--bind', f'{self.bind}:{self.port}',
                '--workers', '1', '--threads', '4', '--worker-tmp-dir', '/tmp', '--timeout', '30',
                '--limit-request-line', '2048', '--limit-request-fields', '40', '--limit-request-field_size', '4096',
                'phone_manager.provision_http:create_app()'])
        self.heartbeat()

    def heartbeat(self):
        if self.child is not None and self.child.poll() is not None:
            raise RuntimeError('Built-in provisioning server stopped; restarting listener is required')
        with self.m.connect() as c:
            c.execute('INSERT OR REPLACE INTO provision_http_health VALUES(1,?,?)', (int(self.enabled), time.time()))

    def close(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=5)
