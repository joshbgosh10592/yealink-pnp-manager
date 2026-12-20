import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlsplit
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for, jsonify
from werkzeug.security import check_password_hash
from werkzeug.exceptions import HTTPException
from .core import ARM_WINDOWS, SafeError, from_env
from .unifi import PoE
from .environment import credentials as environment_credentials
from .access_log import AccessLog, outcome
from .history import history
from . import inventory


def log_page(key, total):
    raw = request.args.get(key, '')
    pages = max(1, (total + 19) // 20)
    number = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 12 else 1
    number = min(max(number, 1), pages)
    all_rows = raw == 'all'
    return dict(key=key, total=total, number=number, pages=pages, all_rows=all_rows,
                limit=-1 if all_rows else 20, offset=0 if all_rows else (number - 1) * 20)


def phone_order(phone, sort):
    name = phone['name'] or phone['unifi_name'] or ''
    ext = phone['extension']
    name_key = (not name, name.casefold())
    ext_key = (not ext, int(ext or 0))
    return (name_key, ext_key, phone['mac']) if sort == 'name' else (ext_key, name_key, phone['mac'])


def create_app(manager=None, credentials=None, origin=None, poe=None):
    m = manager or from_env()
    credentials = credentials or environment_credentials(m)
    origin = origin or os.environ['PUBLIC_ORIGIN']
    parsed = urlsplit(origin)
    http_allowed = os.environ.get('ALLOW_HTTP_MANAGEMENT', 'false')
    if http_allowed not in ('true', 'false'):
        raise ValueError('ALLOW_HTTP_MANAGEMENT must be true or false')
    secure = parsed.scheme == 'https'
    if (parsed.scheme not in ('http', 'https') or (not secure and http_allowed != 'true')
            or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username):
        raise ValueError('PUBLIC_ORIGIN must be an HTTPS origin; direct LAN HTTP requires ALLOW_HTTP_MANAGEMENT=true')
    if len(credentials['session_key']) < 64 or not credentials['password_hash'].startswith('pbkdf2:sha256:'):
        raise ValueError('Use the credential setup utility')
    poe = poe or PoE(m)
    access_log = AccessLog(m, os.environ.get("PROVISION_LOG_DIR", ""))
    app = Flask(__name__)
    zone_name = os.environ.get('DISPLAY_TIMEZONE', '').strip()
    try:
        zone = ZoneInfo(zone_name) if zone_name else datetime.timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError('DISPLAY_TIMEZONE requires an IANA time zone such as America/New_York') from None
    app.jinja_env.globals['display_zone'] = zone_name
    version_file = Path(__file__).with_name('VERSION')
    app.jinja_env.globals['app_version'] = version_file.read_text().strip() if version_file.is_file() else 'dev'
    app.jinja_env.globals["http_outcome"] = outcome
    app.config.update(SECRET_KEY=credentials['session_key'], SESSION_COOKIE_SECURE=secure,
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict',
                      SESSION_COOKIE_NAME='__Host-phone-manager' if secure else 'phone-manager-lan', SESSION_COOKIE_PATH='/',
                      PERMANENT_SESSION_LIFETIME=datetime.timedelta(minutes=30),
                      MAX_CONTENT_LENGTH=8192, MAX_FORM_PARTS=16, MAX_FORM_MEMORY_SIZE=8192,
                      TRUSTED_HOSTS=[parsed.hostname])
    with m.connect() as c:
        inventory.initialize(c)
        c.execute("CREATE INDEX IF NOT EXISTS http_filename ON http_requests(lower(path), audit_id DESC)")
        c.execute('CREATE INDEX IF NOT EXISTS audit_attempt ON audit(attempt)')
        c.execute('CREATE INDEX IF NOT EXISTS attempts_created ON attempts(created)')
        c.execute('CREATE INDEX IF NOT EXISTS attempts_mac_time ON attempts(mac,created)')
        c.execute('CREATE INDEX IF NOT EXISTS attempts_ip_time ON attempts(ip,created)')
        c.execute('CREATE TABLE IF NOT EXISTS login_limit(id INTEGER PRIMARY KEY, start REAL, count INTEGER)')

    def sign(mac, value):
        return hmac.new(app.secret_key.encode(), (mac + '\0' + value).encode(), hashlib.sha256).hexdigest()

    def reject(reason, status):
        g.rejection_reason = reason
        # Only a fixed reason code; never log headers, form data or credentials.
        app.logger.warning('Request rejected: %s', reason)
        abort(status)

    @app.before_request
    def guard():
        if request.host != parsed.netloc:
            reject('host', 400)
        if request.path == '/healthz' and request.method == 'GET':
            return None
        if 'csrf' not in session:
            session['csrf'] = secrets.token_hex(32)
        if request.method != 'GET':
            token = request.form.get('csrf', '')
            if request.headers.get('Origin') != origin:
                reject('origin', 403)
            if not hmac.compare_digest(token.encode(), session['csrf'].encode()):
                reject('csrf', 403)
        if request.path != '/login' and request.endpoint != 'static' and not session.get('admin'):
            return redirect('/login')

    @app.after_request
    def headers(response):
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                 'Referrer-Policy': 'same-origin', 'X-Frame-Options': 'DENY',
                                 'Content-Security-Policy': "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
        return response

    @app.errorhandler(Exception)
    def failure(e):
        if isinstance(e, HTTPException):
            messages = {
                'host': 'Request rejected: management address mismatch. Use the configured HTTPS hostname.',
                'origin': 'Request rejected: browser origin check failed. Open the configured HTTPS login page directly, reload it, and try again.',
                'csrf': 'Request rejected: login or form session expired or cookies unavailable. Reload the page, allow cookies for this site, and try again.',
            }
            if getattr(g, 'rejection_reason', None) in messages:
                return messages[g.rejection_reason], e.code
            return 'Request rejected.', e.code
        # Never include exception strings, request bodies or configuration data.
        app.logger.error('Management request failed; details suppressed')
        return 'Operation failed. Refresh and check the audit log before retrying.', 500

    @app.route('/healthz')
    def health():
        with m.connect() as c:
            c.execute('SELECT 1').fetchone()
        return 'ok'

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if request.method == 'POST':
            now = time.time()
            with m.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT * FROM login_limit WHERE id=1').fetchone()
                count = row['count'] if row and now - row['start'] < 60 else 0
                start = row['start'] if count else now
                if count >= 5:
                    return 'Too many login attempts. Wait one minute.', 429
                c.execute('INSERT OR REPLACE INTO login_limit VALUES(1,?,?)', (start, count + 1))
            valid = check_password_hash(credentials['password_hash'], request.form.get('password', ''))
            if valid and hmac.compare_digest(request.form.get('username', ''), credentials['username']):
                session.clear()
                session.update(admin=True, csrf=secrets.token_hex(32))
                session.permanent = True
                with m.connect() as c:
                    m.event(c, 'admin', 'login')
                return redirect('/')
            with m.connect() as c:
                m.event(c, 'anonymous', 'login_failed')
            flash('Sign-in failed.')
        return render_template('login.html', management_secure=secure)

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect('/login')

    @app.get('/')
    def index():
        access_status = access_log.sync()
        with m.connect() as c:
            if inventory.refresh(c):
                flash('More file history is available. Refresh to continue importing phones.')
        audit_http_only = request.args.get("audit") == "http"
        with m.lock(), m.connect() as c:
            m.expire(c)
            c.execute("UPDATE poe_actions SET state='expired' WHERE state IN ('preview','combined_preview') AND expires<=?", (time.time(),))
        sort = 'name' if request.args.get('sort') == 'name' else 'extension'
        # Keep long read-only history queries outside the SIP listener's lock.
        with m.connect() as c:
            c.execute('BEGIN')
            devices = sorted(inventory.devices(c), key=lambda d: phone_order(d, sort))
            prefix = access_log.origin.path or '/'
            armed = {row['mac']: row for row in c.execute(
                "SELECT mac,ip,profile,expires,mode FROM attempts WHERE state='armed' AND expires>?", (time.time(),))}
            for d in devices:
                d['authorization'] = armed.get(d['mac'])
                d['latest_cfg'] = c.execute("""SELECT a.at,h.ip,h.status,h.target,h.delivery,h.bytes,a.actor
                    FROM http_requests h JOIN audit a ON a.id=h.audit_id
                    WHERE lower(h.path)=? AND h.method='GET' ORDER BY a.at DESC,a.id DESC LIMIT 1""",
                    (prefix.lower() + d['mac'] + '.cfg',)).fetchone()
            attempts_page = log_page('attempts', c.execute('SELECT count(*) FROM attempts').fetchone()[0])
            poe_page = log_page('poe', c.execute('SELECT count(*) FROM poe_actions').fetchone()[0])
            count_sql = 'SELECT count(*) FROM http_requests' if audit_http_only else 'SELECT count(*) FROM audit'
            logs_page = log_page('logs', c.execute(count_sql).fetchone()[0])
            attempts = history(c, attempts_page['limit'], attempts_page['offset'])
            events = c.execute('''SELECT a.*, h.ip AS http_ip, h.method AS http_method,
                                  h.path AS http_path, h.status AS http_status, h.bytes AS http_bytes,
                                  h.target AS http_target, h.delivery AS http_delivery
                                  FROM audit a LEFT JOIN http_requests h ON h.audit_id=a.id
                                  WHERE (?=0 OR h.audit_id IS NOT NULL)
                                  ORDER BY a.at DESC, a.id DESC LIMIT ? OFFSET ?''',
                               (int(audit_http_only), logs_page['limit'], logs_page['offset'])).fetchall()
            health = c.execute('SELECT * FROM health WHERE id=1').fetchone()
            http_health = c.execute('SELECT * FROM provision_http_health WHERE id=1').fetchone()
            poe_history = c.execute('''SELECT mac,label,device,port,mode,state,created FROM poe_actions
                                       ORDER BY created DESC,id DESC LIMIT ? OFFSET ?''',
                                    (poe_page['limit'], poe_page['offset'])).fetchall()

        state = {p['key']: 'all' if p['all_rows'] else p['number']
                 for p in (attempts_page, poe_page, logs_page) if p['all_rows'] or p['number'] > 1}
        if sort == 'name':
            state['sort'] = sort
        if audit_http_only:
            state['audit'] = 'http'

        def dashboard(anchor, **changes):
            return url_for('index', _anchor=anchor, **{**state, **changes})

        assigned_ports = poe.assigned_ports()
        for d in devices:
            if d['port'] is None:
                continue
            d['assigned_port'] = assigned_ports.get(d['mac'])
            try:
                link = m.link_state(d['mac'])
                d['preview'] = sign(d['mac'], json.dumps([d['profile'], link]))
                d['link'] = 'Absent' if link == 'absent' else 'Existing approved symlink'
            except SafeError as e:
                d['link'], d['preview'] = str(e), None
        profiles = []
        for name in m.profiles:
            try:
                m.target(name)
                profiles.append((name, True))
            except SafeError:
                profiles.append((name, False))
        return render_template('index.html', dashboard=dashboard, sort=sort,
                               attempts_page=attempts_page, poe_page=poe_page, logs_page=logs_page,
                               management_secure=secure, devices=devices, attempts=attempts, events=events,
                               access_status=access_status, audit_http_only=audit_http_only,
                               builtin_http=http_health and http_health["enabled"],
                               builtin_http_healthy=http_health and time.time() - http_health["beat"] < 10,
                               profiles=profiles, dry=m.dry_run, writes=m.writes, arm_windows=ARM_WINDOWS, poe_history=poe_history,
                               healthy=health and time.time() - health['beat'] < 10,
                               listener_mode=health['mode'] if health else 'unknown')

    @app.post('/inventory/<mac>')
    def details(mac):
        try:
            inventory.save(m, poe, mac, request.form)
            flash('UniFi name refreshed.' if request.form.get('action') == 'lookup' else 'Phone details saved.')
        except SafeError as exc:
            flash(str(exc))
        return redirect('/')

    @app.post('/device/<mac>/<action>')
    def device(mac, action):
        try:
            if request.form.get('confirm') != 'yes':
                raise SafeError('Explicit confirmation is required.')
            if action == 'assign':
                profile = request.form.get('profile')
                if profile is None:
                    raise SafeError('Select a profile or None.')
                current = m.link_state(mac)
                with m.connect() as c:
                    d = c.execute('SELECT profile FROM devices WHERE mac=?', (mac,)).fetchone()
                if not d or not hmac.compare_digest(sign(mac, json.dumps([d['profile'], current])), request.form.get('preview', '')):
                    raise SafeError('Assignment preview changed or expired. Refresh and confirm again.')
                result = m.change_assignment(mac, profile or None, current, d['profile'])
                flash({'simulated':'Assignment simulated. Inventory and symlinks were not changed.',
                       'applied':'Profile assigned and its MAC symlink is in place.',
                       'cleared':'Assignment cleared. The approved MAC symlink is absent; profile files and model links were not changed.'}[result])
            elif action == 'apply':
                raise SafeError('The separate apply step has been removed. Refresh and use Assign profile.')
            elif action == 'arm':
                try:
                    ttl = int(request.form.get('ttl', ''))
                except ValueError:
                    raise SafeError('Invalid expiry.') from None
                try:
                    m.arm(mac, request.form.get('ip'), ttl, request.form.get('reviewed_profile', ''))
                except SafeError as exc:
                    with m.connect() as c:
                        device_row = c.execute('SELECT profile FROM devices WHERE mac=?', (mac,)).fetchone()
                        if device_row:
                            m.event(c, 'admin', getattr(exc, 'audit_code', 'arm_rejected'), mac,
                                    profile=device_row['profile'])
                    raise
            else:
                abort(404)
            if action == 'arm':
                flash('One-shot authorization recorded. Waiting for this device to send discovery.')
        except SafeError as e:
            flash(str(e))
        return redirect('/')

    @app.route('/unifi/<mac>/setup', methods=['GET', 'POST'])
    def poe_setup(mac):
        try:
            if request.method == 'POST':
                if request.form.get('confirm') != 'yes':
                    raise SafeError('Confirm the direct phone port before saving.')
                poe.save_mapping(mac, request.form.get('site', ''), request.form.get('device', ''),
                                 request.form.get('port', ''), request.form.get('revision', ''))
                flash('UniFi port assignment saved. No power-cycle command was sent. You can now review a PoE restart.')
                return redirect('/')
            selection = poe.selection(mac, request.args.get('site', ''), request.args.get('device', ''))
            return render_template('unifi_setup.html', mac=mac, selection=selection, error=None)
        except SafeError as e:
            return render_template('unifi_setup.html', mac=mac, selection=None, error=str(e)), 400

    @app.post('/restart/review')
    def restart_review():
        try:
            return jsonify(poe.plan(request.form.get('profile'), request.form.get('ttl', type=int),
                                    request.form.get('mac')))
        except SafeError as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/restart/confirm')
    def restart_confirm():
        if request.form.get('confirm') != 'yes':
            return jsonify(error='Confirm the displayed phones and ports first.'), 400
        try:
            return jsonify(message=poe.execute(request.form.get('id', ''), combined=True))
        except SafeError as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/unifi/<mac>/preview')
    def poe_preview(mac):
        try:
            preview = poe.preview(mac)
            return render_template('poe.html', preview=preview)
        except SafeError as e:
            flash(str(e))
            return redirect('/')

    @app.post('/unifi/confirm')
    def poe_confirm():
        try:
            if request.form.get('confirm') != 'yes':
                raise SafeError('Explicit confirmation is required.')
            flash(poe.execute(request.form.get('preview', '')))
        except SafeError as e:
            flash(str(e))
        return redirect('/')

    @app.post('/cancel/<aid>')
    def cancel(aid):
        try:
            m.cancel(aid)
            flash('Pending attempt cancelled.')
        except SafeError as e:
            flash(str(e))
        return redirect('/')

    @app.template_filter('display_time')
    def display_time(value):
        return datetime.datetime.fromtimestamp(value, zone).strftime('%Y-%m-%d %H:%M:%S %Z')

    return app
