import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

import rescue_dialog_server as web
import rescue_tools as tools


class RescueDialogServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)
        cls.server = web.make_server(cls.pack, 0, cls.root)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.ids = {s['id']: s['event_id'] for s in cls.pack['scenarios']}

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

    def query(self, scene='S01', message='救护进度如何？'):
        return self.http('POST', f'/api/readonly-dialog/rescue/{self.ids[scene]}/messages',
                         json.dumps({'message': message, 'client_request_id': 'WEB_TEST'}), {'Content-Type': 'application/json'})

    def test_assets_list_health_and_csp(self):
        for path in ('/', '/rescue-dialog.js', '/dialog.css'):
            status, body, csp = self.http('GET', path)
            self.assertEqual(status, 200)
            self.assertTrue(body)
            self.assertIn("default-src 'self'", csp)
        status, body, _ = self.http('GET', '/api/readonly-dialog/events')
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)['data']), 8)
        self.assertFalse(json.loads(self.http('GET', '/api/readonly-dialog/health')[1])['model_connected'])

    def test_same_request_trace_and_all_initial_source_kinds(self):
        status, body, _ = self.query('S06', '进度和移交还缺什么？')
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response['client_request_id'], 'WEB_TEST')
        self.assertEqual(response['request_id'], response['data']['request_id'])
        self.assertEqual(response['data']['trace'][-1]['event'], 'final')
        kinds = set()
        for event_id in self.ids.values():
            scope = tools.bind_scope(self.pack['database'], event_id, 'SOURCE37', self.root)
            _, refs = tools.validate_current(scope)
            for ref in refs:
                kinds.add(ref['record_kind'])
                status, body, _ = self.http('GET', f"/api/readonly-dialog/rescue/{event_id}/sources/{ref['record_id']}")
                self.assertEqual(status, 200, body)
                source = json.loads(body)['data']
                self.assertEqual(source['basis'], scope.basis)
                self.assertEqual(source['record'], ref)
                self.assertTrue(source['rows'])
        self.assertEqual(kinds, {'event', 'fact_review', 'task', 'task_action', 'handover'})

    def test_original_handover_is_local_only_and_retains_receipt_text(self):
        scope = tools.bind_scope(self.pack['database'], self.ids['S06'], 'LOCAL37', self.root)
        value = tools.invoke_tool(scope, 'get_handover_destination', {}, 'T1')
        self.assertNotIn('合成回执编号', json.dumps(value, ensure_ascii=False))
        ref = next(r for r in value['citations'] if r['record_kind'] == 'handover')
        original = web.source_record(scope, ref['record_id'])
        self.assertIn('合成回执编号', json.dumps(original, ensure_ascii=False))
        self.assertFalse(original['model_connected'])

    def test_bad_json_extra_bounds_origin_and_domain(self):
        path = f"/api/readonly-dialog/rescue/{self.ids['S01']}/messages"
        for body in ('{bad', '{"message":"进度","message":"去向","client_request_id":"X"}',
                     json.dumps({'message': '进度', 'client_request_id': 'X', 'object_id': 'E999999'}),
                     json.dumps({'message': ' ' * 10, 'client_request_id': 'X'}),
                     json.dumps({'message': 'x' * 1001, 'client_request_id': 'X'}), 'x' * 8193):
            self.assertEqual(self.http('POST', path, body, {'Content-Type': 'application/json'})[0], 422)
        self.assertEqual(self.http('POST', path, '{}', {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.http('POST', path, '{}', {'Content-Type': 'application/json', 'Origin': 'https://example.com'})[0], 403)
        self.assertEqual(self.http('POST', '/api/readonly-dialog/conflict/O000001/messages', '{}')[0], 403)

    def test_cross_event_source_and_business_writes_rejected(self):
        for record in ['event:2', 'task:1', 'handover:1', 'closure:1', 'event:999999']:
            self.assertEqual(self.http('GET', f"/api/readonly-dialog/rescue/{self.ids['S01']}/sources/{record}")[0], 404)
        for path in ['/api/v1/events', '/api/v1/tasks/T000001/actions', '/api/v1/handovers/H000001/actions']:
            self.assertEqual(self.http('POST', path, '{}')[0], 403)
        self.assertEqual(self.http('GET', '/api/readonly-dialog/events?all=true')[0], 422)
        self.assertEqual(self.http('POST', '/api/readonly-dialog/rescue/E999999/messages',
                                  json.dumps({'message': '进度', 'client_request_id': 'X'}), {'Content-Type': 'application/json'})[0], 403)

    def test_queries_and_sources_preserve_all_rows(self):
        with tools.readonly(self.pack['database']) as con:
            before = tools.database_digest(con)
        for scene in self.ids:
            for message in ['进度？', '移交？', '还缺什么？']:
                self.assertEqual(self.query(scene, message)[0], 200)
        self.assertEqual(self.query(message='有人受伤了')[0], 200)
        with tools.readonly(self.pack['database']) as con:
            self.assertEqual(before, tools.database_digest(con))


if __name__ == '__main__':
    unittest.main()
