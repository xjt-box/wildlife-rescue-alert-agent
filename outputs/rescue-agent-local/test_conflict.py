import copy
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import conflict
from conflict_server import make_server
from storage import ApiError

CASES = json.loads((Path(__file__).with_name('test_fixtures') / 'conflict_cases.json').read_text(encoding='utf-8'))


class RuleTests(unittest.TestCase):
    def test_sixteen_frozen_design_cases(self):
        for case in CASES['evaluation_cases']:
            with self.subTest(case=case['id']):
                facts = copy.deepcopy(CASES['default_observation']) | case['override']
                area = CASES['area'] | case.get('area_override', {})
                result = conflict.evaluate(facts, CASES['evaluation_at'], area)
                self.assertEqual(result['outcome'], case['expected']['outcome'])
                for key in ('distance_m', 'age_seconds', 'range_m', 'draft_allowed'):
                    if key in case['expected']:
                        self.assertEqual(result[key], case['expected'][key])
                self.assertFalse(result['notice_created'])
                self.assertFalse(result['model_connected'])

    def test_unverified_values_and_unknown_fields_do_not_pass(self):
        base = CASES['default_observation']
        for changes in ({'verified_fields': []}, {'point_m': None}, {'uncertainty_m': None}, {'personnel_threat': 'unknown'}):
            self.assertEqual(conflict.evaluate(base | changes, CASES['evaluation_at'])['outcome'], 'needs_verification')

    def test_no_rounding_at_border_and_no_geographic_coordinates(self):
        base = CASES['default_observation']
        result = conflict.evaluate(base | {'point_m': [400.001, 50], 'uncertainty_m': 0}, CASES['evaluation_at'])
        self.assertEqual(result['outcome'], 'rule_not_matched')
        result = conflict.evaluate(base | {'coordinate_system': 'WGS84'}, CASES['evaluation_at'])
        self.assertEqual(result['outcome'], 'needs_verification')


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / 'conflict.sqlite3'
        conflict.initialize(self.db)
        self.original = {'description': '合成村边疑似野猪 <script>alert(1)</script>', 'source_type': 'camera',
                         'source_record_id': 'CAM-TEST-01', 'observed_at': '2026-11-03T09:50:00+08:00',
                         'personnel_threat': 'unknown'}
        self.counter = 0
        self.record = self.perform('create', None, self.original)[0]
        self.id = self.record['public_id']

    def tearDown(self):
        self.temp.cleanup()

    def perform(self, action, public_id, payload, key=None):
        self.counter += 1
        return conflict.perform(self.db, action, public_id, payload, key or ('request-test-'+str(self.counter)), 'REQ_test_'+str(self.counter))

    def review(self, **changes):
        payload = {'expected_version': 1, 'facts': {key: CASES['default_observation'][key] for key in conflict.FIELDS | {'coordinate_system', 'verified_fields'}},
                   'reviewer': '合成核实人', 'source': '合成相机和巡护记录', 'reason': '首次核实'}
        payload.update(changes)
        return payload

    def detail(self):
        with conflict.connect(self.db) as con:
            value = conflict.detail(con, self.id)
        con.close()
        return value

    def test_closed_loop_immutable_original_and_history(self):
        self.perform('evaluate', self.id, {'expected_version': 1})
        self.assertEqual(self.detail()['evaluations'][0]['result']['outcome'], 'needs_verification')
        self.perform('review', self.id, self.review())
        with patch('conflict.now', return_value=CASES['evaluation_at']):
            self.perform('evaluate', self.id, {'expected_version': 2})
            value = self.detail()
        self.assertEqual(value['original'], self.original)
        self.assertEqual(value['evaluations'][0]['result']['outcome'], 'suggest_reminder')
        self.assertTrue(value['evaluations'][1]['basis_stale'])
        self.assertEqual(len(value['reviews']), 1)

    def test_idempotent_actions_and_receipt_conflicts(self):
        payload = self.review()
        first = self.perform('review', self.id, payload, 'request-review-same')[0]
        second, replayed = self.perform('review', self.id, payload, 'request-review-same')
        self.assertTrue(replayed)
        self.assertEqual(first, second)
        with self.assertRaises(ApiError):
            self.perform('review', self.id, payload | {'reason': 'changed'}, 'request-review-same')
        self.assertEqual(len(self.detail()['reviews']), 1)

    def test_duplicate_source_does_not_duplicate_observation(self):
        second = self.perform('create', None, self.original)[0]
        self.assertEqual(self.id, second['public_id'])
        with self.assertRaises(ApiError) as caught:
            self.perform('create', None, self.original | {'description': 'changed'})
        self.assertEqual(caught.exception.code, 'SOURCE_CONFLICT')

    def test_concurrent_review_only_one_current_version(self):
        payload = self.review()
        def submit(index):
            try:
                conflict.perform(self.db, 'review', self.id, payload, 'concurrent-'+str(index), 'REQ_concurrent')
                return 'saved'
            except ApiError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(submit, [1, 2])), ['saved', 'VERSION_CONFLICT'])
        self.assertEqual(len(self.detail()['reviews']), 1)

    def test_old_evaluation_stale_after_review_and_with_time(self):
        self.perform('review', self.id, self.review())
        with patch('conflict.now', return_value=CASES['evaluation_at']):
            self.perform('evaluate', self.id, {'expected_version': 2})
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            self.assertTrue(self.detail()['evaluations'][0]['time_stale'])
        self.perform('review', self.id, self.review(expected_version=2, reason='补充来源'))
        self.assertTrue(self.detail()['evaluations'][0]['basis_stale'])

    def test_unverified_review_cannot_clear_original_emergency(self):
        self.perform('create', None, self.original | {'source_record_id': 'URGENT-01', 'personnel_threat': 'reported_ongoing_danger'})
        urgent_id = 'O000002'
        facts = self.review()['facts'] | {'verified_fields': []}
        self.perform('review', urgent_id, self.review(facts=facts))
        self.perform('evaluate', urgent_id, {'expected_version': 2})
        with conflict.connect(self.db) as con:
            value = conflict.detail(con, urgent_id)
        con.close()
        self.assertEqual(value['evaluations'][0]['result']['outcome'], 'urgent_human_attention')

    def test_unrelated_database_and_rescue_filename_rejected(self):
        with self.assertRaises(ApiError):
            conflict.initialize(Path(self.temp.name) / 'rescue.sqlite3')
        other = Path(self.temp.name) / 'unrelated' / 'conflict.sqlite3'
        other.parent.mkdir()
        con = sqlite3.connect(other)
        con.execute('CREATE TABLE personal(note TEXT)');con.commit();con.close()
        before = other.read_bytes()
        with self.assertRaises(ApiError):
            conflict.initialize(other)
        self.assertEqual(before, other.read_bytes())

    def test_invalid_facts_and_extra_action_fields_rejected(self):
        for facts in (self.review()['facts'] | {'point_m': [float('inf'), 0]}, self.review()['facts'] | {'verified_fields': ['unsupported']}):
            with self.assertRaises(ApiError):
                self.perform('review', self.id, self.review(facts=facts))
        with self.assertRaises(ApiError):
            self.perform('evaluate', self.id, {'expected_version': 1, 'send': True})


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / 'conflict.sqlite3'
        conflict.initialize(self.db)
        self.id = conflict.perform(self.db, 'create', None, {'description':'合成HTTP案例', 'source_type':'camera',
            'source_record_id':'HTTP-01', 'observed_at':None, 'personnel_threat':'unknown'}, 'request-test-1', 'REQ_http')[0]['public_id']
        self.server = make_server(self.db, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.temp.cleanup()

    def http(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        con.request(method, path, body, headers or {})
        response = con.getresponse();status, data = response.status, response.read();con.close()
        return status, data

    def test_field_review_explains_empty_missing_information(self):
        status,page=self.http('GET','/')
        self.assertEqual(status,200)
        self.assertIn('placeholder="没有资料缺口请留空"',page.decode('utf-8'))

    def test_http_receipt_origin_host_and_body_rejections(self):
        prefix = '/api/conflict/observations/' + self.id
        self.assertEqual(self.http('GET', prefix)[0], 200)
        self.assertEqual(self.http('GET', '/api/conflict/receipts/request-test-1')[0], 200)
        self.assertEqual(self.http('POST', prefix+'/evaluations', '{}', {'Origin': 'https://other.invalid'})[0], 403)
        self.assertEqual(self.http('GET', prefix, headers={'Host':'localhost'})[0], 403)
        self.assertEqual(self.http('POST', prefix+'/notices', '{}')[0], 404)
        for body in ('{"expected_version":1,"expected_version":1}', '{"expected_version":1e999}'):
            self.assertEqual(self.http('POST', prefix+'/evaluations', body, {'Content-Type':'application/json','Idempotency-Key':'http-key-test'})[0], 422)
        self.assertEqual(self.http('GET', prefix+'?model=external')[0], 422)


if __name__ == '__main__':
    unittest.main()
