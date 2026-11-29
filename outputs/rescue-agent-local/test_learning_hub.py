import http.client
import json
import socket
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import learning_hub as hub


def rows(db):
    connection = sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)
    try:
        names = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {n: connection.execute('SELECT * FROM "' + n.replace('"', '""') + '" ORDER BY rowid').fetchall() for n in names}
    finally:
        connection.close()


class LearningHubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.server = hub.make_hub(0, cls.root)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.server.session.close()
        cls.temp.cleanup()

    def http(self, method, path, port=None, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', port or self.server.server_port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def test_five_real_services_and_isolated_databases(self):
        session = self.server.session
        snapshot = session.snapshot()
        self.assertEqual(len(snapshot['services']), 5)
        self.assertTrue(all(s['available'] for s in snapshot['services']))
        self.assertEqual(sum(s['read_only'] for s in snapshot['services']), 3)
        self.assertFalse(snapshot['model_connected'])
        self.assertFalse(snapshot['daily_database_used'])
        databases = [Path(e['database']).resolve() for e in session.entries]
        self.assertEqual(len(set(databases)), 5)
        self.assertTrue(all(p.is_relative_to(session.folder.resolve()) for p in databases))
        for entry in session.entries:
            status, content, headers = self.http('GET', '/', entry['server'].server_port)
            self.assertEqual(status, 200)
            self.assertIn(b'<html', content)
            self.assertIn("default-src 'self'", headers['Content-Security-Policy'])

    def test_hub_assets_session_documents_and_no_cache(self):
        for path in ['/', '/learning.js', '/learning.css', '/api/learning/session', '/documents/route', '/documents/index', '/documents/prd']:
            status, content, headers = self.http('GET', path)
            self.assertEqual(status, 200, (path, content))
            self.assertTrue(content)
            self.assertEqual(headers['Cache-Control'], 'no-store')
        body = json.loads(self.http('GET', '/api/learning/session')[1])
        self.assertEqual(body['data']['session_id'], self.server.session.folder.name)
        self.assertNotIn('database', body['data']['services'][0])

    def test_reject_write_origin_host_query_and_arbitrary_files(self):
        self.assertEqual(self.http('POST', '/api/learning/session', body='{}')[0], 403)
        self.assertEqual(self.http('POST', '/api/v1/events', body='{}')[0], 403)
        self.assertEqual(self.http('POST', '/api/learning/session', body='{}', headers={'Origin': 'https://example.org'})[0], 403)
        self.assertEqual(self.http('GET', '/api/learning/session', headers={'Host': 'example.org'})[0], 403)
        for path in ['/documents/../../data/rescue.sqlite3', '/documents/%2e%2e/server.py', '/documents/unknown', '/data/rescue.sqlite3']:
            self.assertEqual(self.http('GET', path)[0], 404)
        self.assertEqual(self.http('GET', '/api/learning/session?root=elsewhere')[0], 422)

    def test_materials_open_current_delivery_documents(self):
        snapshot = json.loads(self.http('GET', '/api/learning/session')[1])['data']
        advertised = {entry['url']: entry['title'] for entry in snapshot['documents']}
        expected = {
            '/documents/route': ('本机演示路线', '第145D15步_救护与预警本机演示路线.md'),
            '/documents/guide': ('当前使用说明', '当前使用说明.md'),
            '/documents/status': ('当前交付状态', '当前交付状态.md'),
        }
        for url, (title, filename) in expected.items():
            with self.subTest(url=url):
                self.assertEqual(advertised.get(url), title)
                status, content, headers = self.http('GET', url)
                self.assertEqual(status, 200)
                self.assertEqual(content, (hub.ROOT.parent / filename).read_bytes())
                self.assertEqual(headers['Content-Type'], 'text/plain; charset=utf-8')

    def test_refresh_preserves_session_and_every_row(self):
        session = self.server.session
        directories = set(self.root.iterdir())
        before = {e['id']: rows(e['database']) for e in session.entries}
        for _ in range(2):
            body = json.loads(self.http('GET', '/api/learning/session')[1])['data']
            self.assertEqual(body['session_id'], session.folder.name)
        self.assertEqual({e['id']: rows(e['database']) for e in session.entries}, before)
        self.assertEqual(set(self.root.iterdir()), directories)

    def test_conflict_return_stays_inside_learning_session(self):
        entries = self.server.session.entries
        content = self.http('GET', '/', entries[1]['server'].server_port)[1].decode('utf-8')
        self.assertIn('class="conflict-back" href="' + entries[0]['url'] + '"', content)
        self.assertNotIn('http://127.0.0.1:8790/', content)

    def test_readonly_services_reject_business_writes(self):
        for entry in self.server.session.entries:
            if entry['read_only']:
                self.assertEqual(self.http('POST', '/api/v1/events', entry['server'].server_port, '{}')[0], 403)

    def test_reference_page_only_on_new_rescue_workflow(self):
        port = self.server.session.entries[0]['server'].server_port
        self.assertIn(b'href="/references"', self.http('GET', '/', port)[1])
        self.assertEqual(self.http('GET', '/references', port)[0], 200)
        status, content, _ = self.http('POST', '/api/references/open', port, '{}',
                                     {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertIn('capability', json.loads(content)['data'])

    def test_second_session_new_folder_close_releases_own_ports(self):
        second = hub.LearningSession(self.root)
        second.start()
        ports = [e['server'].server_port for e in second.entries]
        folder = second.folder
        self.assertNotEqual(second.folder, self.server.session.folder)
        try:
            self.assertTrue(all(s['available'] for s in second.snapshot()['services']))
            entry = second.entries[-1]
            entry['server'].shutdown()
            entry['thread'].join()
            entry['server'].server_close()
            self.assertFalse(second.snapshot()['services'][-1]['available'])
        finally:
            second.close()
        for port in ports:
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)
        self.assertTrue((folder / 'session.json').exists())
        self.assertTrue(all(s['available'] for s in self.server.session.snapshot()['services']))

    def test_constructor_failure_closes_previously_allocated_servers(self):
        made = []
        original = hub.rescue_server.make_server

        def remember(*args, **kwargs):
            service = original(*args, **kwargs)
            made.append(service)
            return service

        with patch.object(hub.rescue_server, 'make_server', side_effect=remember), patch.object(
                hub.conflict_demo, 'create_pack', side_effect=OSError('synthetic init fault')):
            with self.assertRaises(OSError):
                hub.LearningSession(self.root)
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].socket.fileno(), -1)


if __name__ == '__main__':
    unittest.main()
