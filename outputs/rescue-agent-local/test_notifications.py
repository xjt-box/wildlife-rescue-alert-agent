import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import conflict as c
import notifications as n
import reminders as r
import test_conflict
import test_reminders
from storage import ApiError


class NotificationTests(unittest.TestCase):
    setUp = test_reminders.DraftTests.setUp
    call = test_reminders.DraftTests.call
    detail = test_reminders.DraftTests.detail
    payload = test_reminders.DraftTests.payload
    create = test_reminders.DraftTests.create
    approve = test_reminders.DraftTests.approve

    def reviewed(self):
        self.create()
        self.call('review_draft', self.approve())

    def confirm(self, key=None):
        return self.call('confirm_notification', self.payload(actor='演示确认人', note='核对模拟正文', checked=True), key)

    def action(self, **changes):
        value = self.detail()
        record = value['notifications'][0]
        return {'expected_version': value['record_version'], 'notification_id': record['id'],
                'expected_notification_version': record['version'], 'actor': '演示操作人', 'note': '本地演练', **changes}

    def attempt(self, scenario='failed', key=None):
        return self.call('attempt_notification', self.action(scenario=scenario, checked=True), key)

    def test_frozen_confirmation_failure_retry_delivered_no_received(self):
        self.reviewed();self.confirm()
        self.assertEqual(self.detail()['notifications'][0]['status'], 'ready')
        self.attempt('failed');self.attempt('delivered')
        value = self.detail()['notifications'][0]
        self.assertEqual(value['status'], 'delivered')
        self.assertEqual([a['attempt_number'] for a in value['attempts']], [2, 1])
        self.assertFalse(value['received_confirmed'])
        self.assertFalse(value['snapshot']['real_notification_sent'])
        self.assertEqual(value['snapshot']['draft']['content'], self.detail()['reminders'][0]['snapshot']['content'])
        with self.assertRaises(ApiError):
            self.attempt('delivered')

    def test_unknown_blocks_retry_and_reconciles_original_only(self):
        for scenario, final in [('unknown_delivered', 'delivered'), ('unknown_failed', 'failed')]:
            with self.subTest(scenario=scenario):
                self.reviewed() if not self.detail()['reminders'] else None
                if self.detail()['notifications']:
                    self.call('revise_draft', self.payload(content='重新演练', editor='甲', reason='乙'))
                    self.call('review_draft', self.approve())
                self.confirm();self.attempt(scenario)
                with self.assertRaises(ApiError):
                    self.attempt('failed')
                before = self.detail()['notifications'][0]
                self.call('resolve_notification', self.action())
                after = self.detail()['notifications'][0]
                self.assertEqual(after['id'], before['id'])
                self.assertEqual(after['status'], final)
                self.assertEqual(len(after['attempts']), 1)
                self.assertEqual(after['attempts'][0]['initial_status'], 'unknown')
                self.assertIsNotNone(after['attempts'][0]['resolution'])

    def test_no_review_and_expiry_block_confirmation_and_attempt(self):
        with self.assertRaises(ApiError):
            self.confirm()
        self.create()
        with self.assertRaises(ApiError):
            self.confirm()
        self.call('review_draft', self.approve())
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            with self.assertRaises(ApiError):
                self.confirm()
        self.confirm()
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            with self.assertRaises(ApiError):
                self.attempt()
        self.assertEqual(len(self.detail()['notifications'][0]['attempts']), 0)

    def test_fact_area_rule_recipient_template_changes_block_attempt(self):
        self.reviewed();self.confirm()
        for target, value in [('conflict.AREA', c.AREA | {'record_version': 2}), ('conflict.RULE', 'next-rule'),
                              ('reminders.RECIPIENT', r.RECIPIENT | {'record_version': 2}), ('reminders.TEMPLATE', 'next-template')]:
            with self.subTest(target=target), patch(target, value):
                self.assertTrue(self.detail()['notifications'][0]['basis_stale'])
                with self.assertRaises(ApiError):
                    self.attempt()
        self.call('review', self.review | {'expected_version': 2, 'reason': '重新核实'})
        with self.assertRaises(ApiError):
            self.attempt()

    def test_edit_stales_old_notification_and_new_review_needs_new_confirmation(self):
        self.reviewed();self.confirm()
        frozen = self.detail()['notifications'][0]['snapshot']
        self.call('revise_draft', self.payload(content='更正后的正文', editor='甲', reason='乙'))
        with self.assertRaises(ApiError):
            self.attempt()
        with self.assertRaises(ApiError):
            self.confirm()
        self.call('review_draft', self.approve());self.confirm()
        values = self.detail()['notifications']
        self.assertEqual(len(values), 2)
        self.assertEqual(values[1]['snapshot'], frozen)
        self.assertTrue(values[1]['basis_stale'])
        self.assertFalse(values[0]['basis_stale'])

    def test_historical_unknown_receipt_can_resolve_after_expiry_and_edit(self):
        self.reviewed();self.confirm();self.attempt('unknown_delivered')
        self.call('revise_draft', self.payload(content='更正', editor='甲', reason='乙'))
        with patch('conflict.now', return_value='2026-11-03T10:30:01+08:00'):
            self.call('resolve_notification', self.action())
            value = self.detail()['notifications'][0]
            self.assertEqual(value['status'], 'delivered')
            self.assertTrue(value['basis_stale'])
            self.assertTrue(value['time_stale'])
            self.assertFalse(value['received_confirmed'])
        self.assertEqual(len(value['attempts']), 1)

    def test_confirmation_and_attempt_receipt_replay(self):
        self.reviewed()
        payload = self.payload(actor='甲', note='乙', checked=True)
        a = self.call('confirm_notification', payload, 'notification-confirm-key')[0]
        b, replayed = self.call('confirm_notification', payload, 'notification-confirm-key')
        self.assertEqual(a, b);self.assertTrue(replayed)
        with self.assertRaises(ApiError):
            self.confirm()
        change = self.action(scenario='failed', checked=True)
        a = self.call('attempt_notification', change, 'notification-attempt-key')[0]
        b, replayed = self.call('attempt_notification', change, 'notification-attempt-key')
        self.assertEqual(a, b);self.assertTrue(replayed)
        with self.assertRaises(ApiError):
            self.call('attempt_notification', change | {'scenario': 'delivered'}, 'notification-attempt-key')
        self.assertEqual(len(self.detail()['notifications'][0]['attempts']), 1)

    def test_concurrent_confirmation_and_attempt_versions(self):
        self.reviewed()
        payload = self.payload(actor='甲', note='乙', checked=True)
        def run(action, data):
            def submit(index):
                try:
                    c.perform(self.db, action, self.id, data, action+'-parallel-'+str(index), 'REQ_parallel')
                    return 'saved'
                except ApiError as exc:
                    return exc.code
            with ThreadPoolExecutor(max_workers=2) as pool:
                return list(pool.map(submit, [1, 2]))
        self.assertCountEqual(run('confirm_notification', payload), ['saved', 'NOTIFICATION_EXISTS'])
        self.assertCountEqual(run('attempt_notification', self.action(scenario='failed', checked=True)),
                              ['saved', 'NOTIFICATION_VERSION_CONFLICT'])
        self.assertEqual(len(self.detail()['notifications'][0]['attempts']), 1)

    def test_invalid_parameters_and_cross_observation_id_rejected(self):
        self.reviewed();self.confirm()
        for change in ({'checked': 1}, {'scenario': []}, {'scenario': 'real_sms'}, {'send': True},
                       {'notification_id': True}, {'expected_notification_version': 0}, {'actor': ' '}, {'note': 'x'*501}):
            with self.subTest(change=change), self.assertRaises(ApiError):
                self.call('attempt_notification', self.action(scenario='failed', checked=True) | change)
        other = self.call('create', {'description': '其他观测', 'source_type': 'patrol', 'source_record_id': 'OTHER',
            'observed_at': None, 'personnel_threat': 'unknown'}, public_id=None)[0]['public_id']
        with self.assertRaises(ApiError) as caught:
            self.call('attempt_notification', self.action(scenario='failed', checked=True) | {'expected_version': 1}, public_id=other)
        self.assertEqual(caught.exception.code, 'NOT_FOUND')

    def test_six_table_migration_preserves_draft_and_review_rows(self):
        self.reviewed()
        with c.connect(self.db) as con:
            con.execute('DROP TABLE conflict_tracking_actions');con.execute('DROP TABLE conflict_field_reviews');con.execute('DROP TABLE conflict_tracking')
            con.execute('DROP TABLE conflict_received_feedback')
            con.execute('DROP TABLE conflict_notification_attempts');con.execute('DROP TABLE conflict_notifications')
            before = [tuple(row) for row in con.execute('SELECT * FROM conflict_draft_history')]
        c.initialize(self.db);c.initialize(self.db)
        with c.connect(self.db) as con:
            self.assertEqual(before, [tuple(row) for row in con.execute('SELECT * FROM conflict_draft_history')])
        self.confirm();self.attempt('delivered')


class NotificationHttpTests(test_conflict.HttpTests):
    def test_only_simulated_routes_are_available(self):
        prefix = '/api/conflict/observations/' + self.id
        headers = {'Content-Type': 'application/json', 'Idempotency-Key': 'notify-http-key'}
        self.assertEqual(self.http('POST', prefix+'/simulation-confirmations', json.dumps({
            'expected_version': 1, 'expected_draft_version': 1, 'actor': '甲', 'note': '乙', 'checked': True}), headers)[0], 409)
        for suffix in ('send', 'publish', 'notices', 'received', 'deliveries'):
            self.assertEqual(self.http('POST', prefix+'/'+suffix, '{}', headers)[0], 404)
        health = json.loads(self.http('GET', '/api/conflict/health')[1])
        self.assertFalse(health['notice_enabled']);self.assertFalse(health['model_connected'])
        self.assertTrue(health['simulated_notice_enabled'])


if __name__ == '__main__':
    unittest.main()
