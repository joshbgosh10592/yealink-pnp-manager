import time
from phone_manager.history import history
from phone_manager.access_log import AccessLog
from tests.test_manager import Base, MAC, ADDR, subscribe


class HistoryTests(Base):
    def setUp(self):
        super().setUp()
        AccessLog(self.m)
        self.ready()
        self.aid = self.arm()
        self.listener.handle(subscribe(), ADDR)
        self.listener.handle(self.reply(), ADDR)
        with self.m.connect() as c:
            self.start = c.execute("SELECT at FROM audit WHERE event='notify_sent'").fetchone()[0]
            c.execute('UPDATE attempts SET created=created-44,expires=expires-44')
            c.execute('UPDATE audit SET at=? WHERE event="claimed"', (self.start,))

    def request(self, delta, name, status=200, delivery='complete', method='GET', profile=None, ip=ADDR[0]):
        with self.m.connect() as c:
            key = c.execute("INSERT INTO audit(at,actor,event,mac,profile) VALUES(?,'listener_http','http_request',?,?)",
                            (self.start+delta, MAC, profile)).lastrowid
            c.execute('INSERT INTO http_requests(digest,audit_id,ip,method,path,status,bytes,delivery) VALUES(?,?,?,?,?,?,?,?)',
                      (str(key), key, ip, method, '/' + name, status, 100, delivery))

    def previous(self):
        with self.m.connect() as c:
            return next(a for a in history(c) if a['id'] == self.aid)

    def test_timing_and_stale_directory(self):
        self.request(-6, 'directories/old.xml')
        self.request(1, 'y000000000066.cfg')
        self.request(2, MAC + '.cfg', profile='staff')
        row = self.previous()
        self.assertEqual(row['wait'], '44s')
        self.assertEqual(row['window'], '3 minutes')
        self.assertEqual(set(row['files']), {'Base', 'Assigned profile'})
        self.request(3, 'directories/staff.xml')
        self.assertEqual(self.previous()['files']['Directory']['name'], 'staff.xml')

    def test_failed_or_wrong_file_does_not_confirm_delivery(self):
        self.request(1, MAC + '.cfg', profile='common-area')
        self.request(2, 'y000000000066.cfg', delivery='interrupted')
        self.request(3, 'directory.xml', status=404)
        self.request(4, 'directory.xml', method='HEAD')
        self.request(5, 'directory.xml', ip='192.0.2.15')
        self.request(301, 'directory.xml')
        files = self.previous()['files']
        self.assertEqual(files['Assigned profile']['label'], 'Different profile')
        self.assertEqual(files['Directory']['status'], 404)
        self.assertFalse(any(f['ok'] for f in files.values()))

    def test_next_arm_stops_correlation_and_expired_attempt_has_no_downloads(self):
        aid = self.arm()
        self.request(10, 'directory.xml')
        with self.m.connect() as c:
            c.execute('UPDATE attempts SET expires=? WHERE id=?', (time.time()-1, aid))
            self.m.expire(c)
            rows = history(c)
        self.assertEqual(rows[0]['state'], 'expired')
        self.assertEqual(rows[0]['wait'], 'No discovery recorded')
        self.assertTrue(all(not r['files'] for r in rows))
