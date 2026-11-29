import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import sandbox
from assistant import projection
from server import make_server
from storage import ApiError


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.scope = Path(self.temp.name) / 'sandboxes'
        self.patch = patch.object(sandbox, 'SANDBOX_ROOT', self.scope)
        self.patch.start()
        self.db = sandbox.create_sandbox()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_eight_valid_states_and_separate_creations(self):
        manifest = sandbox.validate_sandbox(self.db)
        self.assertEqual(len(manifest['scenarios']), 8)
        values = [projection(self.db, item['event_id']) for item in manifest['scenarios']]
        self.assertEqual(values[0]['verified_fields'], [])
        self.assertEqual(values[1]['tasks'][0]['status'], 'draft')
        self.assertEqual(values[2]['tasks'][0]['status'], 'accepted')
        self.assertEqual(values[3]['tasks'][0]['status'], 'completed')
        self.assertEqual(values[3]['handovers'], [])
        self.assertEqual(values[4]['handovers'][0]['status'], 'pending')
        self.assertEqual(values[5]['handovers'][0]['status'], 'confirmed')
        self.assertEqual(values[6]['handovers'][0]['status'], 'voided')
        self.assertTrue(values[7]['tasks'][0]['facts_stale'])
        before = self.db.read_bytes()
        second = sandbox.create_sandbox()
        self.assertNotEqual(second, self.db)
        self.assertEqual(before, self.db.read_bytes())

    def test_external_daily_database_rejected_before_read_or_initialize(self):
        outside = Path(self.temp.name) / 'daily.sqlite3'
        outside.write_bytes(b'user content unchanged')
        for operation in [sandbox.validate_sandbox, sandbox.export_bundle,
                          lambda db: make_server(db, 0, synthetic_readonly=True)]:
            with self.assertRaises(ApiError) as caught:
                operation(outside)
            self.assertEqual(caught.exception.code, 'SYNTHETIC_SCOPE_REQUIRED')
        self.assertEqual(outside.read_bytes(), b'user content unchanged')

    def test_plain_database_inside_scope_not_relabelled_synthetic(self):
        plain = self.scope / 'plain.sqlite3'
        con = sqlite3.connect(plain)
        con.execute('CREATE TABLE personal(note TEXT)')
        con.commit()
        con.close()
        before = plain.read_bytes()
        with self.assertRaises(ApiError):
            sandbox.export_bundle(plain)
        self.assertEqual(before, plain.read_bytes())

    def test_changed_fixture_and_corrupted_file_rejected(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE events SET description='changed'")
        con.commit()
        con.close()
        with self.assertRaises(ApiError):
            sandbox.export_bundle(self.db)
        self.db.write_bytes(b'not sqlite')
        with self.assertRaises(ApiError):
            sandbox.validate_sandbox(self.db)

    def test_export_has_only_projected_synthetic_fields(self):
        before = self.db.read_bytes()
        result = sandbox.export_bundle(self.db)
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertEqual(result['data_scope'], 'verified_generated_synthetic')
        self.assertEqual(len(result['scenarios']), 8)
        self.assertFalse(result['model_connected'])
        for private in ['合成交接方', '合成接收方', '合成回执编号', 'raw_text', 'reported_by']:
            self.assertNotIn(private, encoded)
        self.assertEqual(before, self.db.read_bytes())

    def test_readonly_server_rejects_posts_but_supports_reads(self):
        before = self.db.read_bytes()
        server = make_server(self.db, 0, synthetic_readonly=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def request(method, path, payload=None):
                con = http.client.HTTPConnection('127.0.0.1', server.server_port)
                con.request(method, path, body=json.dumps(payload) if payload else None,
                            headers={'Content-Type': 'application/json', 'Idempotency-Key': 'synthetic-write-001'})
                response = con.getresponse()
                status, data = response.status, json.loads(response.read())
                con.close()
                return status, data
            self.assertTrue(request('GET', '/api/v1/health')[1]['synthetic_readonly'])
            for path in ['/api/v1/events', '/api/v1/events/E000001/reviews', '/api/v1/tasks/T000001/actions', '/api/v1/unknown']:
                status, result = request('POST', path, {'description': 'must not save'})
                self.assertEqual(status, 403)
                self.assertEqual(result['error']['code'], 'SYNTHETIC_READ_ONLY')
            self.assertEqual(request('GET', '/api/v1/events')[1]['data']['total'], 8)
            self.assertEqual(request('GET', '/api/v1/events/E000008/assistant-briefing')[0], 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual(before, self.db.read_bytes())


if __name__ == '__main__':
    unittest.main()
