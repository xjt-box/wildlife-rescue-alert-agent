import http.client
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import sandbox
from server import make_server


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {'RESCUE_MODEL_MODE': 'mock'})
        self.env_patch.start()
        self.temp = tempfile.TemporaryDirectory()
        self.patch = patch.object(sandbox, 'SANDBOX_ROOT', Path(self.temp.name) / 'sandboxes')
        self.patch.start()
        self.db = sandbox.create_sandbox()
        self.before = self.db.read_bytes()
        self.server = make_server(self.db, 0, synthetic_readonly=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.patch.stop()
        self.env_patch.stop()
        self.temp.cleanup()

    def request(self, suffix, event='E000006', method='GET'):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        con.request(method, '/api/v1/events/' + event + '/assistant-query' + suffix)
        response = con.getresponse()
        status, value = response.status, json.loads(response.read())
        con.close()
        return status, value

    def health(self):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        con.request('GET', '/api/v1/health')
        response = con.getresponse()
        status, value = response.status, json.loads(response.read())
        con.close()
        return status, value

    def test_health_reports_configured_model_mode_without_values(self):
        mock_health = self.health()[1]
        self.assertEqual(mock_health['model_mode'], 'mock_chat_completions')
        self.assertFalse(mock_health['model_usage_billed'])
        self.assertFalse(mock_health['model_pricing_known'])
        env = {'RESCUE_MODEL_MODE': 'remote', 'RESCUE_MODEL_PROVIDER': 'dashscope',
               'RESCUE_MODEL_BASE_URL': 'https://private-workspace.example/v1',
               'RESCUE_MODEL_NAME': 'private-model', 'DASHSCOPE_API_KEY': 'PRIVATE_SECRET'}
        with patch.dict(os.environ, env):
            status, value = self.health()
        self.assertEqual(status, 200)
        self.assertTrue(value['remote_transport_available'])
        self.assertEqual(value['model_mode'], 'remote_chat_completions')
        self.assertTrue(value['model_usage_billed'])
        self.assertFalse(value['model_pricing_known'])
        encoded = json.dumps(value)
        for secret in (env['RESCUE_MODEL_BASE_URL'], env['RESCUE_MODEL_NAME'], env['DASHSCOPE_API_KEY']):
            self.assertNotIn(secret, encoded)

    def test_three_questions_correlated_readonly_and_mock(self):
        for key in ('progress', 'destination', 'gaps'):
            status, value = self.request('?question=' + key)
            self.assertEqual(status, 200)
            self.assertEqual(value['event_id'], 'E000006')
            self.assertEqual(value['question'], key)
            self.assertEqual(value['request_id'], value['data']['trace']['request_id'])
            self.assertFalse(value['data']['model_connected'])
            self.assertEqual(value['data']['status'], 'advisory')
            self.assertIn('本地模拟', value['data']['answer'])
        self.assertEqual(self.before, self.db.read_bytes())

    def test_question_parameters_rejected_before_adapter(self):
        with patch('model_adapter.run_synthetic_adapter') as adapter:
            for suffix in ('', '?question=', '?question=hello', '?question=progress&question=gaps',
                           '?question=gaps&event=E000001', '?question=gaps&model=external'):
                self.assertEqual(self.request(suffix)[0], 422)
            adapter.assert_not_called()

    def test_daily_environment_rejected_before_adapter(self):
        self.server.synthetic_readonly = False
        with patch('model_adapter.run_synthetic_adapter') as adapter:
            self.assertEqual(self.request('?question=progress')[0], 403)
            adapter.assert_not_called()
        self.assertEqual(self.before, self.db.read_bytes())

    def test_unknown_event_and_post_rejected(self):
        self.assertEqual(self.request('?question=progress', event='E999999')[0], 422)
        self.assertEqual(self.request('?question=progress', method='POST')[0], 403)
        self.assertEqual(self.before, self.db.read_bytes())

    def test_changed_synthetic_database_rejected(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE events SET location_label='changed' WHERE id=1")
        con.commit()
        con.close()
        with patch('model_adapter.mock_send') as send:
            status, value = self.request('?question=progress')
            self.assertEqual(status, 422)
            self.assertEqual(value['error']['code'], 'SYNTHETIC_INVALID')
            send.assert_not_called()

    def test_protocol_stop_is_not_successful_answer(self):
        from model_adapter import HttpReply
        with patch('model_adapter.mock_send', return_value=HttpReply(429, b'private provider error')):
            status, value = self.request('?question=progress')
        self.assertEqual(status, 200)
        self.assertEqual(value['data']['status'], 'needs_human')
        self.assertEqual(value['data']['trace']['stop'], 'MODEL_RATE_LIMITED')
        self.assertNotIn('answer', value['data'])
        self.assertNotIn('private provider error', json.dumps(value))
        self.assertEqual(self.before, self.db.read_bytes())

    def test_query_uses_configured_transport(self):
        from model_adapter import mock_send
        with patch('model_adapter.configured_transport', return_value=(mock_send, 'selected-model', True, 'remote_chat_completions')) as selected:
            status, value = self.request('?question=gaps')
        self.assertEqual(status, 200)
        selected.assert_called_once_with()
        self.assertTrue(value['data']['model_connected'])
        self.assertEqual(value['data']['trace']['mode'], 'remote_chat_completions')
        self.assertEqual(value['data']['trace']['api_calls'][0]['configured_model'], 'selected-model')
        self.assertEqual(self.before, self.db.read_bytes())


if __name__ == '__main__':
    unittest.main()
