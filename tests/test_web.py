import re
import time
from unittest.mock import Mock, patch
from phone_manager import inventory
from phone_manager.core import SafeError
from werkzeug.security import generate_password_hash
from phone_manager.web import create_app
from tests.test_manager import Base, MAC, ADDR, subscribe


class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.origin = 'https://phones.example.test'
        self.app = create_app(self.m, {'username':'admin', 'password_hash':generate_password_hash('test-password-only', method='pbkdf2:sha256:1000'), 'session_key':'a'*96}, self.origin)
        self.client = self.app.test_client()

    def get(self, path='/'):
        return self.client.get(path, base_url=self.origin)

    def csrf(self):
        self.get('/login')
        with self.client.session_transaction(base_url=self.origin) as session:
            return session['csrf']

    def post(self, path, data=None, origin=None):
        return self.client.post(path, data=data, base_url=self.origin, headers={'Origin':origin or self.origin})

    def login(self):
        response = self.post('/login', {'username':'admin','password':'test-password-only','csrf':self.csrf()})
        self.assertEqual(response.status_code, 302)

    def assignment(self, profile):
        page = self.get().get_data(as_text=True)
        preview = re.search(r'name="preview" value="([a-f0-9]+)"', page)[1]
        return self.post(f'/device/{MAC}/assign', {'csrf':self.csrf(), 'profile':profile, 'confirm':'yes', 'preview':preview})

    def test_auth_csrf_origin_and_host(self):
        self.assertEqual(self.get().location, '/login')
        self.assertEqual(self.post('/login', {'username':'admin','password':'test-password-only'}).status_code, 403)
        self.assertEqual(self.post('/login', {'csrf':self.csrf()}, 'https://evil.example').status_code, 403)
        self.assertEqual(self.client.get('/', base_url='https://evil.example').status_code, 400)
        self.login()
        self.assertEqual(self.post(f'/device/{MAC}/arm', {}).status_code, 403)

    def test_login_cookie_and_security_headers(self):
        r = self.get('/login')
        cookie = r.headers['Set-Cookie']
        for expected in ('Secure','HttpOnly','SameSite=Strict','__Host-phone-manager'):
            self.assertIn(expected, cookie)
        self.assertIn("frame-ancestors 'none'", r.headers['Content-Security-Policy'])
        self.assertEqual(r.headers['Cache-Control'], 'no-store')
        self.assertEqual(r.headers['Referrer-Policy'], 'same-origin')
        css = self.get('/static/style.css')
        self.assertEqual(css.status_code, 200)
        css.close()

    def test_null_missing_and_foreign_origins_remain_blocked(self):
        token = self.csrf()
        data = {'csrf':token, 'username':'admin', 'password':'test-password-only'}
        for headers in ({}, {'Origin':'null'}, {'Origin':'https://evil.example'}):
            with self.subTest(headers=headers):
                r = self.client.post('/login', data=data, base_url=self.origin, headers=headers)
                self.assertEqual(r.status_code, 403)
                self.assertIn('browser origin check failed', r.get_data(as_text=True))
        r = self.post('/login', {'username':'admin', 'password':'test-password-only'})
        self.assertEqual(r.status_code, 403)
        self.assertIn('session expired or cookies unavailable', r.get_data(as_text=True))
        self.assertNotIn('test-password-only', r.get_data(as_text=True))
        self.login()

    def test_gui_no_secrets_and_explicit_action(self):
        self.login()
        text = self.get().get_data(as_text=True)
        self.assertIn(MAC, text)
        self.assertIn('Confirm assignment', text)
        self.assertIn('Expires in 1 hour', text)
        self.assertIn('value="900" selected>Expires in 15 minutes', text)
        self.assertIn('None — remove MAC symlink', text)
        self.assertNotIn('Review symlink change', text)
        self.assertNotIn('SECRET-CONFIG-PASSWORD', text)
        self.assertNotIn('test-password-only', text)
        self.assertIn('does not prove a download', text)
        self.post(f'/device/{MAC}/assign', {'csrf':self.csrf(),'profile':'staff'})
        with self.m.connect() as c:
            self.assertIsNone(c.execute('SELECT profile FROM devices').fetchone()[0])
        self.assignment('staff')
        with self.m.connect() as c:
            self.assertEqual(c.execute('SELECT profile FROM devices').fetchone()[0], 'staff')

    def test_audit_retains_attempt_profile_after_reassignment(self):
        self.ready()
        attempt = self.arm()
        with self.m.connect() as c:
            row = c.execute('SELECT * FROM attempts WHERE id=?', (attempt,)).fetchone()
            self.m.transition(c, row, 'sip_acknowledged')
        self.m.assign(MAC, 'common-area')
        self.login()
        page = self.get().get_data(as_text=True)
        audit = page.split('<h2 id="logs">', 1)[1]
        self.assertIn('<th>Event</th><th>Profile</th>', audit)
        self.assertIn('<td>sip_acknowledged</td><td>staff</td>', audit)
        self.assertIn('Download and application are not verified by SIP acknowledgment.', audit)
        self.assertNotIn('SECRET-CONFIG-PASSWORD', audit)

    def test_profile_preview_tampering_rejected(self):
        self.login()
        self.m.assign(MAC, 'staff')
        self.post(f'/device/{MAC}/assign', {'csrf':self.csrf(),'profile':'staff','confirm':'yes','preview':'tampered'})
        self.assertFalse((self.root / (MAC + '.cfg')).exists())

    def test_login_throttling(self):
        token = self.csrf()
        for _ in range(5):
            self.assertEqual(self.post('/login', {'csrf':token,'username':'admin','password':'wrong'}).status_code, 200)
        self.assertEqual(self.post('/login', {'csrf':token}).status_code, 429)

    def test_logout_and_no_get_mutations(self):
        self.login()
        self.assertEqual(self.get(f'/device/{MAC}/arm').status_code, 405)
        self.post('/logout', {'csrf':self.csrf()})
        self.assertEqual(self.get().location, '/login')

    def test_full_authorized_gui_workflow(self):
        self.login()
        self.assignment('staff')
        self.assertTrue((self.root / (MAC + '.cfg')).is_symlink())
        self.post(f'/device/{MAC}/arm', {'csrf':self.csrf(), 'ip':ADDR[0], 'ttl':'3600', 'reviewed_profile':'staff', 'confirm':'yes'})
        with self.m.connect() as c:
            aid, state = c.execute('SELECT id,state FROM attempts').fetchone()
        self.assertEqual(state, 'armed')
        self.assertFalse(self.sent)
        self.post('/cancel/' + aid, {'csrf':self.csrf()})
        self.assertEqual(self.state(aid), 'cancelled')

    def test_none_confirmation_removes_link_and_clears_inventory(self):
        self.login()
        self.assignment('staff')
        self.assignment('')
        self.assertFalse((self.root / (MAC + '.cfg')).is_symlink())
        with self.m.connect() as c:
            self.assertIsNone(c.execute('SELECT profile FROM devices').fetchone()[0])
        self.assertIn('Assignment cleared', self.get().get_data(as_text=True))

    def test_filesystem_error_is_actionable_not_generic_500(self):
        import errno
        from unittest.mock import patch
        self.login()
        with patch('phone_manager.core.os.symlink', side_effect=PermissionError(errno.EACCES, 'PRIVATE-DETAIL')):
            self.assertEqual(self.assignment('staff').status_code, 302)
        page = self.get().get_data(as_text=True)
        self.assertIn('host directory permissions', page)
        self.assertNotIn('PRIVATE-DETAIL', page)
        with self.m.connect() as c:
            self.assertIsNone(c.execute('SELECT profile FROM devices').fetchone()[0])

    def test_http_inventory_then_sip(self):
        self.login()
        mac, ip = '020000000002', '192.0.2.101'
        with self.m.connect() as c:
            for path, status in [('/'+mac+'.boot', 200), ('/y000000000177.cfg', 200),
                                 ('/020000000003.cfg', 404), ('/directories/staff.xml', 200)]:
                event = c.execute("INSERT INTO audit(at,actor,event) VALUES(?, 'listener_http','http_request')", (time.time(),))
                c.execute("""INSERT INTO http_requests(digest,audit_id,ip,method,path,status,bytes,delivery)
                             VALUES(?,?,?,'GET',?,?,99,'complete')""",
                          (str(event.lastrowid), event.lastrowid, ip, path, status))
        page = self.get().get_data(as_text=True)
        self.assertIn('MP54 E2 (inferred)', page)
        self.assertIn(f'href="https://{ip}/"', page)
        self.assertIn('HTTP only', page)
        self.assertNotIn('/device/'+mac, page)
        self.assertNotIn('/inventory/020000000003', page)
        with self.m.connect() as c:
            self.assertIsNone(c.execute('SELECT * FROM devices WHERE mac=?', (mac,)).fetchone())
        url = '/inventory/'+mac
        data = dict(action='save', name='Hall <West>', extension='0012')
        self.assertEqual(self.post(url, data).status_code, 403)
        data['csrf'] = self.csrf()
        self.assertEqual(self.post(url, data).status_code, 302)
        self.post(url, dict(data, extension='12X'))
        self.assertIn('Hall &lt;West&gt; · Ext. 0012', self.get().get_data(as_text=True))
        self.listener.handle(subscribe(mac).replace(b'SIP-T46S', b'MP54 E2'), (ip, 5059))
        page = self.get().get_data(as_text=True)
        self.assertNotIn('HTTP only', page)
        self.assertIn('MP54 E2 · '+ip, page)
        self.assertEqual(page.count('Hall &lt;West&gt; · Ext. 0012'), 1)
        self.assertFalse(self.sent)

    def test_unifi_name_override(self):
        self.login()
        poe = Mock()
        poe.settings.return_value = {'site_id':'11111111-1111-4111-8111-111111111111'}
        client = {'macAddress':MAC, 'ipAddress':ADDR[0], 'name':'Lobby'}
        poe.api_factory.return_value.request.return_value = {'totalCount':1, 'data':[client]}
        inventory.save(self.m, poe, MAC, dict(action='save', name='Desk', extension='007'))
        inventory.save(self.m, poe, MAC, dict(action='lookup'))
        self.assertIn('Desk · Ext. 007', self.get().get_data(as_text=True))
        inventory.save(self.m, poe, MAC, dict(action='save', name='', extension='007'))
        self.assertIn('Lobby · Ext. 007', self.get().get_data(as_text=True))
        client['ipAddress'] = '192.0.2.123'
        with self.assertRaises(SafeError):
            inventory.save(self.m, poe, MAC, dict(action='lookup'))

    def test_collapsed_phone_order(self):
        self.login()
        with self.m.connect() as c:
            for mac, name, ext in [(MAC, 'Ann', '101'), ('020000000002','Zoe','9'), ('020000000003','Ben',None)]:
                c.execute("INSERT OR IGNORE INTO devices(mac,ip,port,seen) VALUES(?,?,5059,1)", (mac,ADDR[0]))
                c.execute("INSERT INTO phone_labels(mac,name,extension) VALUES(?,?,?)", (mac,name,ext))
            c.execute("UPDATE devices SET profile='staff' WHERE mac=?", (MAC,))
        html = self.get().get_data(as_text=True)
        cards = re.findall(r'<article class="phone"><details>\s*<summary>(.*?)</summary>', html, re.S)
        self.assertEqual(len(cards), 3)
        self.assertIn('Zoe · Ext. 9', cards[0])
        self.assertIn('Ann · Ext. 101', cards[1])
        self.assertIn('Profile staff', cards[1])
        self.assertIn(MAC, cards[1])
        self.assertIn('Ben', cards[2])
        html = self.get('/?sort=name').get_data(as_text=True)
        self.assertLess(html.index('Ann'), html.index('Ben'))
        self.assertLess(html.index('Ben'), html.index('Zoe'))

    def test_independent_history_pages(self):
        self.login()
        with self.m.connect() as c:
            for i in range(205):
                token = str(i).zfill(3)
                c.execute("INSERT INTO audit(at,actor,event) VALUES(1,'admin',?)", ('audit'+token,))
                c.execute("""INSERT INTO attempts(id,mac,ip,profile,target,state,created,expires,mode)
                    VALUES(?,?,?,?,'staff.cfg','expired',1,901,'live')""", (token, MAC, ADDR[0], 'profile'+token))
                c.execute("""INSERT INTO poe_actions VALUES(?,?,?,'site','switch',1,?,'rev','live',1,2,NULL,'expired')""",
                          (token, MAC, ADDR[0], 'port'+token))
        first = self.get().get_data(as_text=True)
        for label in ('port','profile','audit'):
            self.assertIn(label+'204', first)
            self.assertNotIn(label+'184', first)
        page = self.get('/?attempts=2&poe=all&logs=all&sort=name').get_data(as_text=True)
        self.assertIn('profile184', page)
        self.assertNotIn('profile204', page)
        self.assertIn('port000', page)
        self.assertIn('audit000', page)
        self.assertIn('attempts=3&amp;poe=all&amp;logs=all&amp;sort=name#attempts', page)
        page = self.get('/?attempts=all&logs=all&audit=http&poe=999999').get_data(as_text=True)
        self.assertIn('profile000', page)
        self.assertNotIn('audit204', page)
        self.assertIn('port000', page)

    def test_browser_clock_and_pinned_timezone(self):
        self.login()
        page = self.get().get_data(as_text=True)
        self.assertIn('/static/clock.js', page)
        self.assertIn('<time data-epoch=', page)
        with patch.dict('os.environ', DISPLAY_TIMEZONE='America/New_York'):
            app = create_app(self.m, {'username':'admin', 'password_hash':'pbkdf2:sha256:test',
                                      'session_key':'a'*96}, self.origin)
            fmt = app.jinja_env.filters['display_time']
            self.assertEqual(fmt(0), '1969-12-31 19:00:00 EST')
            self.assertEqual(fmt(1593561600), '2020-06-30 20:00:00 EDT')

    def test_stale_rejection_and_armed_ip_change(self):
        self.login()
        self.ready()
        with self.m.connect() as c:
            c.execute('UPDATE devices SET seen=0')
        self.post(f'/device/{MAC}/arm', dict(confirm='yes', ttl='900', ip=ADDR[0],
                  reviewed_profile='staff', csrf=self.csrf()))
        page = self.get().get_data(as_text=True)
        self.assertIn('arm_rejected_stale_discovery', page)
        self.assertIn('Not armed.', page)
        self.listener.handle(subscribe(), ADDR)
        self.arm()
        self.assertIn('Armed · staff / live', self.get().get_data(as_text=True))
        self.listener.handle(subscribe(), ('192.0.2.104',5059))
        page = self.get().get_data(as_text=True)
        self.assertIn('discovery_ip_mismatch', page)
        self.assertIn('Authorization is for '+ADDR[0], page)
        self.assertFalse(self.sent)

    def test_phone_ui_links(self):
        self.login()
        page = self.get().get_data(as_text=True)
        for scheme in ('https', 'http'):
            self.assertIn(f'href="{scheme}://{ADDR[0]}/" target="_blank" rel="noopener noreferrer"', page)
        for invalid in ('192.0.2.1@invalid.example', '198.51.100.3'):
            with self.m.connect() as c:
                c.execute('UPDATE devices SET ip=? WHERE mac=?', (invalid, MAC))
            self.assertNotIn('Open phone web UI', self.get().get_data(as_text=True))
