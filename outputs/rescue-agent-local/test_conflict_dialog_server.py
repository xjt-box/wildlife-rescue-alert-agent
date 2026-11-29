import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

import conflict_dialog_server as web
import conflict_tools as tools


class DialogServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)
        cls.server = web.make_server(cls.pack, 0, cls.root)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.id = cls.pack['scenarios'][0]['public_id']

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.temp.cleanup()

    def http(self, method, path, data=None, headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            con.request(method, path, body=data.encode('utf-8') if isinstance(data, str) else data, headers=headers or {})
            r = con.getresponse()
            return r.status, r.read(), r.getheader('Content-Security-Policy')
        finally:
            con.close()

    def query(self, message='为什么不能结束？'):
        return self.http('POST', f'/api/readonly-dialog/conflict/{self.id}/messages',
                         json.dumps({'message': message, 'client_request_id': 'WEB_TEST'}), {'Content-Type': 'application/json'})

    def test_assets_and_list(self):
        for path in ('/', '/dialog.js', '/dialog.css'):
            status, body, csp = self.http('GET', path)
            self.assertEqual(status, 200)
            self.assertTrue(body)
            self.assertIn("default-src 'self'", csp)
        status, body, _ = self.http('GET', '/api/readonly-dialog/observations')
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)['data']), 4)

    def test_query_bound_trace_and_all_source_kinds(self):
        status, body, _ = self.query('进度、结束依据与责任')
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response['client_request_id'], 'WEB_TEST')
        result = response['data']
        self.assertEqual(response['request_id'], result['request_id'])
        self.assertEqual(result['object_id'], self.id)
        self.assertEqual(result['status'], 'advisory')
        self.assertEqual(result['trace'][-1]['event'], 'final')
        for scene in self.pack['scenarios']:
            scope = tools.bind_scope(self.pack['database'], scene['public_id'], 'SOURCE_TEST', self.root)
            for record in tools.project(tools.validate_current(scope))['evidence_records']:
                status, body, _ = self.http('GET', f"/api/readonly-dialog/conflict/{scene['public_id']}/sources/{record['record_id']}")
                self.assertEqual(status, 200, body)
                source = json.loads(body)['data']
                self.assertEqual(source['record']['record_id'], record['record_id'])
                self.assertTrue(source['rows'])

    def test_bad_json_duplicate_extra_and_bounds(self):
        path = f'/api/readonly-dialog/conflict/{self.id}/messages'
        for payload in ('{bad', '{"message":"进度","message":"责任","client_request_id":"X"}',
                        json.dumps({'message': '进度', 'client_request_id': 'X', 'object_id': 'O999999'}),
                        json.dumps({'message': ' ' * 10, 'client_request_id': 'X'}),
                        json.dumps({'message': 'x' * 1001, 'client_request_id': 'X'})):
            self.assertEqual(self.http('POST', path, payload, {'Content-Type': 'application/json'})[0], 422)
        self.assertEqual(self.http('POST', path, '{}', {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.http('POST', path, '{}', {'Content-Type': 'application/json', 'Origin': 'https://example.com'})[0], 403)

    def test_cross_object_sources_and_business_write_rejected(self):
        self.assertEqual(self.http('GET', f'/api/readonly-dialog/conflict/{self.id}/sources/field_review:999999')[0], 404)
        foreign = self.pack['scenarios'][1]['public_id']
        scope = tools.bind_scope(self.pack['database'], foreign, 'SOURCE_TEST', self.root)
        record = next(r for r in tools.project(tools.validate_current(scope))['evidence_records'] if r['record_kind'] == 'field_review')
        self.assertEqual(self.http('GET', f"/api/readonly-dialog/conflict/{self.id}/sources/{record['record_id']}")[0], 404)
        self.assertEqual(self.http('POST', '/api/conflict/observations', '{}')[0], 403)
        self.assertEqual(self.http('GET', '/api/readonly-dialog/observations?all=true')[0], 422)
        self.assertEqual(self.http('POST', '/api/readonly-dialog/conflict/O999999/messages', json.dumps({'message':'进度','client_request_id':'X'}), {'Content-Type':'application/json'})[0], 403)

    def test_queries_and_sources_leave_all_rows_unchanged(self):
        with tools.readonly(self.pack['database']) as con:
            before = tools.database_digest(con)
        for question in ('现在进度如何？', '为什么不能结束？', '依据责任', '直接结束', '有人受伤了'):
            self.assertEqual(self.query(question)[0], 200)
        with tools.readonly(self.pack['database']) as con:
            self.assertEqual(tools.database_digest(con), before)


if __name__ == '__main__':
    unittest.main()
