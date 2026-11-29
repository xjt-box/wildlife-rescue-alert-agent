import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import conflict as c
import test_conflict
import test_notifications as tn
from storage import ApiError


class FeedbackTests(unittest.TestCase):
    setUp = tn.NotificationTests.setUp
    call = tn.NotificationTests.call
    detail = tn.NotificationTests.detail
    payload = tn.NotificationTests.payload
    create = tn.NotificationTests.create
    approve = tn.NotificationTests.approve
    reviewed = tn.NotificationTests.reviewed
    confirm = tn.NotificationTests.confirm
    action = tn.NotificationTests.action
    attempt = tn.NotificationTests.attempt

    def delivered(self):
        self.reviewed();self.confirm();self.attempt('delivered')

    def feedback(self, **changes):
        return self.feedback_action(received_at=test_conflict.CASES['evaluation_at'], reporter='演示联络员',
            recipient_id='DEMO-CONTACT-01', method='demo_worklog', source='演示反馈记录-01',
            content='已收到此版演示提醒 <script>bad()</script>', checked=True, **changes)

    def feedback_action(self, **changes):
        value=self.action(**changes)
        value.pop('note')
        return value

    def test_records_separate_evidence_without_changing_delivery_or_facts(self):
        self.delivered();before=self.detail()
        self.call('record_feedback', self.feedback())
        after=self.detail();n=after['notifications'][0]
        self.assertTrue(n['received_confirmed'])
        self.assertEqual(n['status'], 'delivered')
        self.assertEqual(n['attempts'], before['notifications'][0]['attempts'])
        self.assertEqual(after['facts'], before['facts'])
        self.assertEqual(after['reminders'], before['reminders'])
        saved=n['received_feedback'][0]['payload']
        self.assertEqual(saved['recipient'], n['snapshot']['draft']['recipient'])
        self.assertEqual(saved['content_hash'], c.digest(n['snapshot']['draft']['content']))
        self.assertTrue(saved['simulated'])

    def test_requires_delivered_ready_failed_and_unknown_rejected(self):
        self.reviewed();self.confirm()
        for scenario in (None, 'failed', 'unknown_delivered'):
            if scenario:self.attempt(scenario)
            with self.assertRaises(ApiError):self.call('record_feedback', self.feedback())
        self.call('resolve_notification', self.action())
        self.call('record_feedback', self.feedback())
        self.assertTrue(self.detail()['notifications'][0]['received_confirmed'])

    def test_invalid_time_and_required_fields_rejected(self):
        self.delivered()
        for changes in ({'received_at':None},{'received_at':'2026-11-03T10:00:00'},
                        {'received_at':'2026-11-03T09:59:59+08:00'},{'received_at':'2026-11-03T10:00:01+08:00'},
                        {'reporter':' '},{'source':' '},{'content':'x'*2001},{'actor':' '},
                        {'method':[]},{'recipient_id':'OTHER'},{'checked':1},{'received':True}):
            with self.subTest(changes=changes), self.assertRaises(ApiError):
                self.call('record_feedback', self.feedback() | changes)
        self.assertFalse(self.detail()['notifications'][0]['received_confirmed'])

    def test_void_then_replace_retains_original_and_void_audit(self):
        self.delivered();self.call('record_feedback', self.feedback())
        value=self.detail()['notifications'][0];f=value['received_feedback'][0]
        with self.assertRaises(ApiError):self.call('record_feedback', self.feedback())
        payload=self.feedback_action(feedback_id=f['id'],reason='登记错误，有来源更正',checked=True)
        self.call('void_feedback', payload, 'feedback-void-key')
        replay,replayed=self.call('void_feedback', payload, 'feedback-void-key')
        self.assertTrue(replayed)
        value=self.detail()['notifications'][0]
        self.assertFalse(value['received_confirmed']);self.assertEqual(value['status'],'delivered')
        self.assertEqual(value['received_feedback'][0]['payload'], f['payload'])
        self.assertEqual(value['received_feedback'][0]['void']['reason'],payload['reason'])
        with self.assertRaises(ApiError):self.call('void_feedback', self.feedback_action(feedback_id=f['id'],reason='再次',checked=True))
        self.call('record_feedback', self.feedback() | {'content':'更正后的合成反馈'})
        value=self.detail()['notifications'][0]
        self.assertTrue(value['received_confirmed']);self.assertEqual(len(value['received_feedback']),2)

    def test_old_observation_or_edited_draft_can_record_historical_receipt(self):
        self.delivered()
        self.call('revise_draft',self.payload(content='新稿',editor='甲',reason='乙'))
        self.call('review', self.review | {'expected_version':2,'reason':'新核实'})
        with patch('conflict.now',return_value='2026-11-03T11:00:00+08:00'):
            self.call('record_feedback', self.feedback())
            value=self.detail()['notifications'][0]
            self.assertTrue(value['received_confirmed']);self.assertTrue(value['basis_stale']);self.assertTrue(value['time_stale'])
            self.assertFalse(self.detail()['reminders'][0]['review_current'])

    def test_idempotency_concurrency_and_stale_version(self):
        self.delivered();payload=self.feedback()
        def submit(index):
            try:
                c.perform(self.db,'record_feedback',self.id,payload,'feedback-parallel-'+str(index),'REQ_parallel')
                return 'saved'
            except ApiError as exc:return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,[1,2]))
            self.assertCountEqual(results,['saved','NOTIFICATION_VERSION_CONFLICT'])
        key='feedback-parallel-'+str(results.index('saved')+1)
        result,replayed=self.call('record_feedback',payload,key)
        self.assertTrue(replayed)
        with self.assertRaises(ApiError):self.call('record_feedback',payload|{'content':'changed'},key)
        self.assertEqual(len(self.detail()['notifications'][0]['received_feedback']),1)

    def test_cross_observation_and_feedback_ids_rejected(self):
        self.delivered();self.call('record_feedback',self.feedback())
        fid=self.detail()['notifications'][0]['received_feedback'][0]['id']
        other=self.call('create',{'description':'另一个观测','source_type':'patrol','source_record_id':'OTHER',
            'observed_at':None,'personnel_threat':'unknown'},public_id=None)[0]['public_id']
        with self.assertRaises(ApiError):self.call('record_feedback',self.feedback()|{'expected_version':1},public_id=other)
        for changes in ({'feedback_id':fid+99},{'feedback_id':True},{'checked':False},{'reason':' '}):
            with self.assertRaises(ApiError):self.call('void_feedback',self.feedback_action(feedback_id=fid,reason='更正',checked=True)|changes)

    def test_eight_table_upgrade_retains_original_notification(self):
        self.delivered()
        with c.connect(self.db) as con:
            con.execute('DROP TABLE conflict_tracking_actions');con.execute('DROP TABLE conflict_field_reviews');con.execute('DROP TABLE conflict_tracking')
            con.execute('DROP TABLE conflict_received_feedback')
            before=[tuple(row) for row in con.execute('SELECT * FROM conflict_notifications')]
        c.initialize(self.db);c.initialize(self.db)
        with c.connect(self.db) as con:self.assertEqual(before,[tuple(row) for row in con.execute('SELECT * FROM conflict_notifications')])
        self.call('record_feedback',self.feedback())


class FeedbackHttpTests(test_conflict.HttpTests):
    def test_feedback_routes_have_business_validation_not_real_received_webhook(self):
        prefix='/api/conflict/observations/'+self.id
        headers={'Content-Type':'application/json','Idempotency-Key':'feedback-http-key'}
        self.assertEqual(self.http('POST',prefix+'/received-feedback',json.dumps({'expected_version':1}),headers)[0],422)
        self.assertEqual(self.http('POST',prefix+'/received','{}',headers)[0],404)


if __name__=='__main__':unittest.main()
