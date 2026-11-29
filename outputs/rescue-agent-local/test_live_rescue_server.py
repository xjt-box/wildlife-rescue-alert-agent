import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import live_rescue_server as adapter
import server
from live_rescue import LiveRescueSession
from test_learning_hub import rows


class LiveHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.session = LiveRescueSession.create(Path(self.temp.name))
        self.httpd = server.make_server(self.session.database, 0)
        self.httpd.RequestHandlerClass = adapter.LiveRescueHandler
        self.httpd.live_session = self.session
        self.httpd.live_receipts = adapter.Receipts()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.event = server.save_event(self.session.database, {'description': '合成鸟类报告'}, 'HTTP56_EVENT1', 'SETUP')[0]['public_id']

    def tearDown(self):
        self.session.close()
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            raw = json.dumps(body, ensure_ascii=False).encode() if isinstance(body, dict) else body
            c.request(method, path, raw, {'Content-Type': 'application/json', **(headers or {})})
            r = c.getresponse(); content = r.read()
            return r.status, json.loads(content) if 'application/json' in r.getheader('Content-Type', '') else content
        finally:
            c.close()

    def ask(self, message='还缺什么？'):
        status, value = self.request('POST', '/api/live-rescue/messages', {'event_id': self.event, 'message': message})
        self.assertEqual(status, 200, value)
        return value['data']

    def source_path(self, answer, event=None):
        ref = answer['tool_results'][0]['citations'][0]
        return '/api/live-rescue/source?request_id='+answer['request_id']+'&event_id='+(event or self.event)+'&record_id='+ref['record_id']

    def test_query_and_source_readonly_same_request(self):
        before = rows(self.session.database)
        a = self.ask(); self.assertEqual(a['status'], 'advisory')
        status, b = self.request('GET', self.source_path(a))
        self.assertEqual(status, 200); self.assertEqual(b['data']['request_id'], a['request_id'])
        self.assertEqual(b['data']['basis'], a['basis']); self.assertEqual(b['data']['session_id'], self.session.session_id)
        self.assertEqual(rows(self.session.database), before)

    def test_changed_raw_record_rejects_old_source_and_new_answer_reads_current(self):
        a = self.ask()
        with server.connect(self.session.database) as con:
            con.execute('UPDATE events SET description=?', ('更正后的合成原文',))
        status, b = self.request('GET', self.source_path(a))
        self.assertEqual((status, b['error']['code']), (409, 'CONTEXT_STALE'))
        fresh = self.ask(); self.assertNotEqual(fresh['basis'], a['basis'])

    def test_cross_event_unknown_request_and_unused_source_refused(self):
        a = self.ask()
        self.assertEqual(self.request('GET', self.source_path(a, 'E999999'))[0], 403)
        self.assertEqual(self.request('GET', self.source_path(a).replace(a['request_id'], 'UNKNOWN'))[0], 404)
        self.assertEqual(self.request('GET', self.source_path(a).rsplit('=', 1)[0]+'=event:99999')[0], 403)

    def test_expired_and_evicted_receipts(self):
        self.httpd.live_receipts = adapter.Receipts(limit=1, ttl=600)
        a = self.ask(); b = self.ask()
        self.assertEqual(self.request('GET', self.source_path(a))[0], 404)
        with patch.object(adapter.time, 'monotonic', return_value=10**15):
            self.assertEqual(self.request('GET', self.source_path(b))[0], 410)

    def test_input_limits_extra_fields_duplicate_json_and_queries(self):
        for value in ['', ' '*5, '字'*1001, 5, None]:
            self.assertEqual(self.request('POST', '/api/live-rescue/messages', {'event_id': self.event, 'message': value})[0], 422)
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', {'event_id': self.event, 'message': '进度', 'database': 'daily'})[0], 422)
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', b'{"message":"a","message":"b"}')[0], 422)
        self.assertEqual(self.request('POST', '/api/live-rescue/messages?x=1', {})[0], 422)
        self.assertEqual(self.request('GET', '/api/live-rescue/source?request_id=x')[0], 422)
        self.assertEqual(self.request('GET', '/api/live-rescue/source?request_id=x&event_id='+self.event+'&record_id=event:1&record_id=event:1')[0], 422)

    def test_origin_host_and_unknown_event(self):
        p = {'event_id': self.event, 'message': '进度'}
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', p, {'Origin': 'https://example.org'})[0], 403)
        self.assertEqual(self.request('GET', '/', headers={'Host': 'example.org'})[0], 403)
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', p|{'event_id': 'E999999'})[0], 403)

    def test_write_intent_and_cross_domain_do_not_write(self):
        before = rows(self.session.database)
        for message in ['请帮我确认交接', '查看O000001进度']:
            self.assertNotEqual(self.ask(message)['status'], 'advisory')
        self.assertEqual(rows(self.session.database), before)

    def test_page_injected_only_on_learning_workflow(self):
        self.assertIn(b'/live-rescue.js', self.request('GET', '/')[1])
        for path in ['/live-rescue.js', '/live-rescue.css']:
            self.assertEqual(self.request('GET', path)[0], 200)
        self.assertNotIn('/live-rescue.js', (server.STATIC/'index.html').read_text(encoding='utf-8'))

    def test_closed_or_missing_session_rejected_without_recreation(self):
        self.session.close()
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', {'event_id': self.event, 'message': '进度'})[0], 403)

    def test_missing_database_rejected(self):
        self.session.database.unlink()
        self.assertEqual(self.request('POST', '/api/live-rescue/messages', {'event_id': self.event, 'message': '进度'})[0], 403)
        self.assertFalse(self.session.database.exists())


if __name__ == '__main__':
    unittest.main()
