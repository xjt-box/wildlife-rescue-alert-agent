import http.client
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import conflict as c
import conflict_server
import live_conflict_server as adapter
import learning_hub
from live_conflict import LiveConflictSession
from test_learning_hub import rows
from test_live_conflict import Workflow


class LiveConflictHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.session = LiveConflictSession.create(self.temp.name)
        self.flow = Workflow(self.session, c.now())
        self.object_id = self.flow.object_id
        self.httpd = conflict_server.make_server(self.session.database, 0)
        self.httpd.RequestHandlerClass = adapter.LiveConflictHandler
        self.httpd.live_session = self.session
        self.httpd.live_receipts = adapter.Receipts()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.session.close(); self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            raw = json.dumps(body, ensure_ascii=False).encode() if isinstance(body, dict) else body
            connection.request(method, path, raw, {'Content-Type': 'application/json', **(headers or {})})
            response = connection.getresponse(); content = response.read()
            return response.status, json.loads(content) if 'application/json' in response.getheader('Content-Type', '') else content
        finally:
            connection.close()

    def ask(self, message='当前进度？'):
        status, body = self.request('POST', '/api/live-conflict/messages', {'observation_id': self.object_id, 'message': message})
        self.assertEqual(status, 200, body)
        self.assertEqual(body['request_id'], body['data']['request_id'])
        return body['data']

    def source_path(self, answer, record=None, observation=None):
        ref = record or answer['tool_results'][0]['citations'][0]['record_id']
        return '/api/live-conflict/source?request_id='+answer['request_id']+'&observation_id='+(observation or self.object_id)+'&record_id='+ref

    def test_same_request_queries_and_sources_are_readonly(self):
        before = rows(self.session.database)
        answer = self.ask()
        self.assertEqual(answer['status'], 'advisory')
        status, body = self.request('GET', self.source_path(answer))
        self.assertEqual(status, 200)
        for key in ['request_id', 'object_id', 'session_id', 'basis', 'time_basis']:
            self.assertEqual(body['data'][key], answer[key])
        self.assertEqual(rows(self.session.database), before)

    def test_changed_record_rejects_old_source_and_rebinds(self):
        answer = self.ask()
        with c.connect(self.session.database) as con:
            con.execute("UPDATE conflict_observations SET source_record_id='synthetic-correction'")
        status, body = self.request('GET', self.source_path(answer))
        self.assertEqual((status, body['error']['code']), (409, 'CONTEXT_STALE'))
        self.assertNotEqual(self.ask()['basis'], answer['basis'])

    def test_cross_object_unknown_request_and_unused_record_rejected(self):
        answer = self.ask()
        self.assertEqual(self.request('GET', self.source_path(answer, observation='O999999'))[0], 403)
        self.assertEqual(self.request('GET', self.source_path(answer, record='tracking:999999'))[0], 403)
        self.assertEqual(self.request('GET', self.source_path(answer).replace(answer['request_id'], 'UNKNOWN'))[0], 404)

    def test_expired_and_evicted_receipts(self):
        self.httpd.live_receipts = adapter.Receipts(limit=1)
        first = self.ask(); second = self.ask()
        self.assertEqual(self.request('GET', self.source_path(first))[0], 404)
        with patch('live_rescue_server.time.monotonic', return_value=10**15):
            self.assertEqual(self.request('GET', self.source_path(second))[0], 410)

    def test_strict_json_limits_and_query_shape(self):
        for message in ['', ' '*4, '字'*1001, None, 42]:
            self.assertEqual(self.request('POST', '/api/live-conflict/messages', {'observation_id': self.object_id, 'message': message})[0], 422)
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', {'observation_id': self.object_id, 'message': '进度', 'database': 'daily'})[0], 422)
        for raw in [b'{"message":"a","message":"b"}', b'{"message":NaN}', b'[]', b'bad']:
            self.assertEqual(self.request('POST', '/api/live-conflict/messages', raw)[0], 422)
        self.assertEqual(self.request('POST', '/api/live-conflict/messages?x=1', {})[0], 422)
        self.assertEqual(self.request('GET', '/api/live-conflict/source?request_id=x')[0], 422)
        self.assertEqual(self.request('GET', '/api/live-conflict/source?request_id=x&observation_id='+self.object_id+'&record_id=tracking:1&record_id=tracking:1')[0], 422)
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', {}, {'Content-Type': 'text/plain'})[0], 415)

    def test_origin_host_and_unknown_observation(self):
        payload = {'observation_id': self.object_id, 'message': '进度'}
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', payload, {'Origin': 'https://example.org'})[0], 403)
        self.assertEqual(self.request('GET', '/', headers={'Host': 'example.org'})[0], 403)
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', payload | {'observation_id': 'O999999'})[0], 403)

    def test_write_intent_urgent_and_cross_domain_never_write(self):
        before = rows(self.session.database)
        for message in ['帮我确认结束', 'E000001的进度', '正在追人，有人受伤']:
            answer = self.ask(message)
            self.assertEqual(answer['status'], 'needs_human')
            self.assertEqual(answer['tool_results'], [])
            self.assertEqual(self.request('GET', self.source_path(answer, record='observation:'+self.object_id))[0], 403)
        self.assertEqual(rows(self.session.database), before)

    def test_confirmation_review_and_observation_expiry_reject_sources(self):
        instant = c.now()
        with patch('conflict.now', return_value=instant):
            self.flow.instant = instant
            self.flow.ready(); self.flow.closure('submit')
            answer = self.ask('结束条件？')
        for deadline in [self.flow.confirm_by, self.flow.deadline,
                         (c.timestamp(self.flow.observed)+timedelta(minutes=30, seconds=1)).isoformat()]:
            with self.subTest(deadline=deadline), patch('conflict.now', return_value=deadline):
                status, body = self.request('GET', self.source_path(answer))
                self.assertEqual((status, body['error']['code']), (409, 'DEADLINE_EXPIRED'))
                self.assertEqual(self.ask('结束条件？')['status'], 'advisory')

    def test_page_assets_only_on_adapter(self):
        self.assertIn(b'/live-conflict.js', self.request('GET', '/')[1])
        for path in ['/live-conflict.js', '/live-conflict.css']:
            self.assertEqual(self.request('GET', path)[0], 200)
        self.assertNotIn('/live-conflict.js', (adapter.STATIC/'conflict.html').read_text(encoding='utf-8'))

    def test_closed_and_missing_sessions_do_not_recreate_database(self):
        self.session.database.unlink()
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', {'observation_id': self.object_id, 'message': '进度'})[0], 403)
        self.assertFalse(self.session.database.exists())
        self.session.close()
        self.assertEqual(self.request('POST', '/api/live-conflict/messages', {'observation_id': self.object_id, 'message': '进度'})[0], 403)

    def test_demo_factory_only_creates_new_host_sessions(self):
        second = LiveConflictSession.create_demo(Path(self.temp.name)/'demo')
        try:
            with c.connect(second.database) as con:
                objects = [r[0] for r in con.execute('SELECT public_id FROM conflict_observations')]
            self.assertEqual(len(objects), 4)
            self.assertNotEqual(second.database, self.session.database)
            self.assertEqual(second.answer(objects[0], '进度')['status'], 'advisory')
        finally:
            second.close()

    def test_learning_handler_and_capability_lifecycle(self):
        session = learning_hub.LearningSession(Path(self.temp.name)/'hub')
        try:
            service = session.entries[1]['server']
            self.assertIs(service.live_session, session.live_conflict)
            self.assertTrue(issubclass(service.RequestHandlerClass, adapter.LiveConflictHandler))
            filename, title = learning_hub.DOCS['prd']
            self.assertEqual(filename, '项目设计.md')
            self.assertEqual(title, '项目设计')
            self.assertTrue((learning_hub.ROOT.parent / filename).is_file())
        finally:
            session.close()
        self.assertTrue(session.live_conflict._closed)
        self.assertTrue(session.live_rescue._closed)


if __name__ == '__main__':
    unittest.main()
