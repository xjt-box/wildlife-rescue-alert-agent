import copy
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import conflict as c
import reminders as r
from storage import ApiError
import test_conflict

CASES = test_conflict.CASES


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / 'conflict.sqlite3'
        c.initialize(self.db)
        self.clock = patch('conflict.now', return_value=CASES['evaluation_at'])
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.addCleanup(self.temp.cleanup)
        self.counter = 0
        self.id = self.call('create', {'description': '合成野猪报告', 'source_type': 'camera',
            'source_record_id': 'DRAFT-01', 'observed_at': CASES['default_observation']['observed_at'],
            'personnel_threat': 'unknown'}, public_id=None)[0]['public_id']
        self.review = {'expected_version': 1, 'facts': {key: copy.deepcopy(CASES['default_observation'][key])
                       for key in c.FIELDS | {'coordinate_system', 'verified_fields'}},
                       'reviewer': '演示核实人', 'source': '合成巡护', 'reason': '首次核实'}
        self.call('review', self.review)
        self.call('evaluate', {'expected_version': 2})

    def call(self, action, payload, key=None, public_id='current'):
        self.counter += 1
        return c.perform(self.db, action, self.id if public_id == 'current' else public_id, payload,
                         key or 'draft-request-'+str(self.counter), 'REQ_draft_'+str(self.counter))

    def detail(self):
        with c.connect(self.db) as con:
            return c.detail(con, self.id)

    def payload(self, **changes):
        value = self.detail()
        return {'expected_version': value['record_version'],
                'expected_draft_version': value['reminders'][0]['version'] if value['reminders'] else 0, **changes}

    def create(self):
        self.call('draft', self.payload(evaluation_id=self.detail()['evaluations'][0]['id']))

    def approve(self):
        return self.payload(reviewer='演示审阅人', note='已核对', checked_facts=True, checked_content=True)

    def test_create_edit_review_and_edit_invalidates_review(self):
        self.create()
        self.call('revise_draft', self.payload(content='人工修改 <script>test</script>', editor='修改人', reason='补充'))
        self.call('review_draft', self.approve())
        value = self.detail()['reminders'][0]
        self.assertTrue(value['review_current'])
        self.assertEqual(value['snapshot']['review']['content_hash'], c.digest(value['snapshot']['content']))
        self.assertEqual(len(value['history']), 3)
        self.call('revise_draft', self.payload(content='再次更正', editor='修改人', reason='更正'))
        value = self.detail()['reminders'][0]
        self.assertFalse(value['review_current'])
        self.assertIsNone(value['snapshot']['review'])
        self.assertEqual(value['history'][1]['snapshot']['status'], 'reviewed')
        self.assertTrue(all(not h['snapshot']['notice_created'] for h in value['history']))

    def test_time_expiry_blocks_create_edit_and_review(self):
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            with self.assertRaises(ApiError):
                self.create()
        self.create()
        self.call('review_draft', self.approve())
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            self.assertFalse(self.detail()['reminders'][0]['review_current'])
            self.assertTrue(self.detail()['reminders'][0]['time_stale'])
            for action, payload in [('revise_draft', self.payload(content='更正', editor='甲', reason='乙')),
                                     ('review_draft', self.approve())]:
                with self.assertRaises(ApiError):
                    self.call(action, payload)

    def test_fact_change_rebuild_requires_new_evaluation_and_preserves_history(self):
        self.create()
        self.call('review_draft', self.approve())
        self.call('review', self.review | {'expected_version': 2, 'reason': '重新核实'})
        self.assertTrue(self.detail()['reminders'][0]['basis_stale'])
        with self.assertRaises(ApiError):
            self.call('review_draft', self.approve())
        with self.assertRaises(ApiError):
            self.create()
        self.call('evaluate', {'expected_version': 3})
        self.create()
        value = self.detail()['reminders'][0]
        self.assertEqual(value['version'], 3)
        self.assertEqual(value['snapshot']['status'], 'draft')
        self.assertEqual(value['history'][1]['snapshot']['status'], 'reviewed')

    def test_area_rule_recipient_and_template_versions_invalidate(self):
        self.create()
        self.call('review_draft', self.approve())
        for target, value in [('conflict.AREA', c.AREA | {'record_version': 2}),
                              ('conflict.RULE', 'next-rule'),
                              ('reminders.RECIPIENT', r.RECIPIENT | {'record_version': 2}),
                              ('reminders.TEMPLATE', 'next-template')]:
            with self.subTest(target=target), patch(target, value):
                self.assertTrue(self.detail()['reminders'][0]['basis_stale'])
                self.assertFalse(self.detail()['reminders'][0]['review_current'])
                with self.assertRaises(ApiError):
                    self.call('review_draft', self.approve())
                with self.assertRaises(ApiError):
                    self.call('revise_draft', self.payload(content='改', editor='甲', reason='乙'))

    def test_all_ineligible_rule_cases_block_drafts(self):
        for case in CASES['evaluation_cases']:
            if case['expected']['outcome'] == 'suggest_reminder':
                continue
            with self.subTest(case=case['id']):
                facts = CASES['default_observation'] | case['override']
                with patch('conflict.facts_for', return_value=facts), patch('conflict.AREA', CASES['area'] | case.get('area_override', {})):
                    with self.assertRaises(ApiError):
                        self.create()
        with patch('reminders.RECIPIENT', r.RECIPIENT | {'active': False}):
            with self.assertRaises(ApiError):
                self.create()

    def test_idempotency_and_concurrent_single_draft(self):
        payload = self.payload(evaluation_id=self.detail()['evaluations'][0]['id'])
        first = self.call('draft', payload, 'same-draft-key')[0]
        second, replayed = self.call('draft', payload, 'same-draft-key')
        self.assertTrue(replayed)
        self.assertEqual(first, second)
        with self.assertRaises(ApiError):
            self.call('draft', payload | {'evaluation_id': 999}, 'same-draft-key')
        with self.assertRaises(ApiError):
            self.create()
        # Competing revisions must serialize on the same draft version.
        change = self.payload(content='并发修改', editor='甲', reason='乙')
        def submit(index):
            try:
                c.perform(self.db, 'revise_draft', self.id, change, 'parallel-key-'+str(index), 'REQ_parallel')
                return 'saved'
            except ApiError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(submit, [1, 2])), ['saved', 'DRAFT_VERSION_CONFLICT'])
        self.assertEqual(len(self.detail()['reminders']), 1)
        self.assertEqual(len(self.detail()['reminders'][0]['history']), 2)

    def test_concurrent_creation_only_one_current_draft(self):
        payload = self.payload(evaluation_id=self.detail()['evaluations'][0]['id'])
        def submit(index):
            try:
                c.perform(self.db, 'draft', self.id, payload, 'create-parallel-'+str(index), 'REQ_create')
                return 'saved'
            except ApiError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(submit, [1, 2])), ['saved', 'DRAFT_VERSION_CONFLICT'])
        self.assertEqual(len(self.detail()['reminders']), 1)
        self.assertEqual(len(self.detail()['reminders'][0]['history']), 1)

    def test_invalid_review_content_versions_and_cross_observation(self):
        self.create()
        for payload in [self.approve() | {'checked_facts': False}, self.approve() | {'checked_content': 1},
                        self.approve() | {'reviewer': ' '}, self.approve() | {'send': True},
                        self.approve() | {'expected_draft_version': True}, self.approve() | {'expected_version': 1}]:
            with self.assertRaises(ApiError):
                self.call('review_draft', payload)
        for content in (' ', 'x'*2001, 42):
            with self.assertRaises(ApiError):
                self.call('revise_draft', self.payload(content=content, editor='甲', reason='乙'))
        other = self.call('create', {'description': '另一合成记录', 'source_type': 'patrol', 'source_record_id': 'OTHER',
            'observed_at': None, 'personnel_threat': 'unknown'}, public_id=None)[0]['public_id']
        self.call('review', self.review, public_id=other)
        self.call('evaluate', {'expected_version': 2}, public_id=other)
        with self.assertRaises(ApiError):
            self.call('draft', {'expected_version': 2, 'expected_draft_version': 0,
                'evaluation_id': self.detail()['evaluations'][0]['id']}, public_id=other)

    def test_legacy_four_table_migration_preserves_rows(self):
        with c.connect(self.db) as con:
            con.execute('DROP TABLE conflict_tracking_actions');con.execute('DROP TABLE conflict_field_reviews');con.execute('DROP TABLE conflict_tracking')
            con.execute('DROP TABLE conflict_received_feedback')
            con.execute('DROP TABLE conflict_notification_attempts')
            con.execute('DROP TABLE conflict_notifications')
            con.execute('DROP TABLE conflict_drafts')
            con.execute('DROP TABLE conflict_draft_history')
            before = [tuple(row) for row in con.execute('SELECT * FROM conflict_observations')]
        c.initialize(self.db)
        c.initialize(self.db)
        with c.connect(self.db) as con:
            self.assertEqual(before, [tuple(row) for row in con.execute('SELECT * FROM conflict_observations')])
        self.create()


class DraftHttpTests(test_conflict.HttpTests):
    def test_draft_route_and_no_send_route(self):
        prefix = '/api/conflict/observations/' + self.id
        headers = {'Content-Type': 'application/json', 'Idempotency-Key': 'draft-http-key'}
        self.assertEqual(self.http('POST', prefix+'/drafts', json.dumps({
            'expected_version': 1, 'expected_draft_version': 0, 'evaluation_id': 1}), headers)[0], 409)
        for name in ('notices', 'publish', 'send', 'deliveries'):
            self.assertEqual(self.http('POST', prefix+'/'+name, '{}', headers)[0], 404)
        data = json.loads(self.http('GET', '/api/conflict/health')[1])
        self.assertFalse(data['notice_enabled'])
        self.assertFalse(data['model_connected'])


if __name__ == '__main__':
    unittest.main()
