import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import conflict as c
from storage import ApiError
import test_field_reviews as ft
import test_conflict


class ClosureTests(unittest.TestCase):
    setUp=ft.FieldTests.setUp
    call=ft.FieldTests.call
    detail=ft.FieldTests.detail
    payload=ft.FieldTests.payload
    create=ft.FieldTests.create
    approve=ft.FieldTests.approve
    reviewed=ft.FieldTests.reviewed
    confirm=ft.FieldTests.confirm
    action=ft.FieldTests.action
    attempt=ft.FieldTests.attempt
    track_payload=ft.FieldTests.track_payload
    start=ft.FieldTests.start
    field_payload=ft.FieldTests.field_payload

    def ready(self):
        self.start()
        self.call('record_field_review',self.field_payload(coverage='complete',uncovered_note='',
                  personnel_threat='no_current_threat_reported',disposition='recommend_end',missing_information=''))

    def closure(self):
        return self.detail()['tracking']['closure']

    def cp(self, action='submit', **changes):
        t=self.detail()['tracking'];cl=t['closure']
        value={'expected_version':self.detail()['record_version'],'expected_tracking_version':t['version'],
               'expected_closure_version':cl['version'],'actor':'演示审阅人','reason':'有来源核对'}
        if action in ('submit','confirm'):value['expected_basis']=cl['basis_digest']
        if action=='submit':value.update(checked_signals=True,responsible='后续巡护岗',confirm_by='2026-11-03T10:30:00+08:00',
            unresolved=[{'notification_id':n['id'],'reason':'继续核对原通知','responsible':'演示通知岗'} for n in cl['unresolved_notifications']])
        if action=='confirm':value.update(checked_evidence=True,checked_unresolved=True)
        if action=='reopen':value.update(source='新线索引用',responsible='新责任人',next_review_at='2026-11-03T12:00:00+08:00')
        return value|changes

    def submit(self):
        self.call('submit_tracking_closure',self.cp())

    def test_two_step_close_preserves_notifications_and_field_history(self):
        self.ready();before=self.detail();self.submit()
        self.assertEqual(self.closure()['state'],'pending')
        self.call('confirm_tracking_closure',self.cp('confirm'))
        d=self.detail();self.assertEqual(d['tracking']['status'],'closed')
        self.assertEqual(d['notifications'],before['notifications']);self.assertEqual(d['facts'],before['facts'])
        self.assertEqual(d['tracking']['reviews'],before['tracking']['reviews'])
        self.assertEqual(len(self.closure()['history']),2)
        self.assertEqual(self.closure()['history'][0]['payload']['proposal']['unresolved'][0]['responsible'],'演示通知岗')
        self.assertFalse(self.closure()['evidence_changed_after_close'])

    def test_partial_unknown_danger_missing_and_no_recommendation_block(self):
        self.start()
        for changes in ({},{'coverage':'complete','personnel_threat':'unknown'},
                        {'coverage':'complete','personnel_threat':'reported_ongoing_danger'},
                        {'coverage':'complete','personnel_threat':'no_current_threat_reported','disposition':'continue_tracking'},
                        {'coverage':'complete','personnel_threat':'no_current_threat_reported','disposition':'recommend_end'}):
            self.call('record_field_review',self.field_payload(**changes))
            with self.subTest(changes=changes),self.assertRaises(ApiError):self.submit()

    def test_unresolved_plans_exact_and_checks_strict(self):
        self.ready()
        for changes in ({'unresolved':[]},{'unresolved':[{'notification_id':True,'reason':'x','responsible':'y'}]},
                        {'unresolved':[{'notification_id':1,'reason':'','responsible':'y'}]},
                        {'checked_signals':1},{'expected_basis':'stale'},{'expected_tracking_version':True},
                        {'expected_closure_version':True},{'actor':' '},{'send':True}):
            with self.subTest(changes=changes),self.assertRaises(ApiError):self.call('submit_tracking_closure',self.cp(**changes))
        self.submit()
        for changes in ({'checked_evidence':False},{'checked_unresolved':1}):
            with self.assertRaises(ApiError):self.call('confirm_tracking_closure',self.cp('confirm',**changes))

    def test_deadline_bounds_and_exact_expiry_readonly(self):
        self.ready()
        for deadline in ('2026-11-03T10:00:00+08:00','2026-11-03T11:00:01+08:00','2026-11-03T10:30:00'):
            with self.assertRaises(ApiError):self.call('submit_tracking_closure',self.cp(confirm_by=deadline))
        self.submit();payload=self.cp('confirm')
        with patch('conflict.now',return_value='2026-11-03T10:30:00+08:00'):
            cl=self.closure();self.assertTrue(cl['expired']);self.assertEqual(cl['state'],'tracking')
            with self.assertRaises(ApiError):self.call('confirm_tracking_closure',payload)
            self.assertEqual(len(self.closure()['history']),1)

    def test_draft_notification_field_area_rule_changes_stale_proposal(self):
        for kind in ('draft','notification','field','area','rule','facts'):
            with self.subTest(kind=kind):
                self.setUp()
                self.ready()
                self.submit();payload=self.cp('confirm')
                if kind=='draft':self.call('revise_draft',self.payload(content='新正文',editor='甲',reason='变更'))
                if kind=='notification':self.attempt('delivered')
                if kind=='field':self.call('record_field_review',self.field_payload())
                if kind=='facts':self.call('review',self.review|{'expected_version':self.detail()['record_version']})
                with patch('conflict.AREA',c.AREA|({'record_version':2} if kind=='area' else {})),patch('conflict.RULE','changed' if kind=='rule' else c.RULE):
                    self.assertEqual(self.closure()['state'],'tracking')
                    with self.assertRaises(ApiError):self.call('confirm_tracking_closure',payload)

    def test_withdraw_reopen_preserves_history_and_requires_fresh_field(self):
        self.ready();self.submit();self.call('withdraw_tracking_closure',self.cp('withdraw'))
        self.assertEqual(self.closure()['state'],'tracking');self.submit()
        self.call('confirm_tracking_closure',self.cp('confirm'))
        with self.assertRaises(ApiError):self.call('record_field_review',self.field_payload())
        with self.assertRaises(ApiError):self.call('reopen_tracking',self.cp('reopen',source=''))
        self.call('reopen_tracking',self.cp('reopen'))
        self.assertEqual(self.closure()['state'],'tracking');self.assertFalse(self.closure()['can_submit'])
        self.assertEqual(len(self.closure()['history']),5)
        self.assertEqual(self.detail()['tracking']['responsible'],'新责任人')
        self.call('record_field_review',self.field_payload(coverage='complete',personnel_threat='no_current_threat_reported',disposition='recommend_end',missing_information=''))
        self.assertTrue(self.closure()['can_submit'])

    def test_idempotency_and_concurrent_single_confirmation(self):
        self.ready();p=self.cp();self.call('submit_tracking_closure',p,'closure-submit-key')
        self.assertTrue(self.call('submit_tracking_closure',p,'closure-submit-key')[1])
        with self.assertRaises(ApiError):self.call('submit_tracking_closure',p|{'reason':'更改'},'closure-submit-key')
        payload=self.cp('confirm')
        def run(i):
            try:c.perform(self.db,'confirm_tracking_closure',self.id,payload,'parallel-close-'+str(i),'REQ_parallel');return 'saved'
            except ApiError:return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertCountEqual(list(pool.map(run,[1,2])),['saved','conflict'])
        self.assertEqual(len(self.closure()['history']),2)

    def test_cross_observation_cannot_confirm_foreign_proposal(self):
        self.ready();self.submit();payload=self.cp('confirm');original=self.id
        other=self.call('create',{'description':'另一合成记录','source_type':'patrol','source_record_id':'CLOSE-OTHER',
                               'observed_at':None,'personnel_threat':'unknown'},public_id=None)[0]
        self.id=other['public_id']
        with self.assertRaises(ApiError):self.call('confirm_tracking_closure',payload|{'expected_version':1})
        self.id=original;self.assertEqual(self.closure()['state'],'pending')

    def test_eleven_table_upgrade_keeps_rows_and_reinitializes(self):
        self.ready()
        with c.connect(self.db) as con:
            con.execute('DROP TABLE conflict_tracking_actions')
            before=[tuple(r) for r in con.execute('SELECT * FROM conflict_field_reviews')]
        c.initialize(self.db);c.initialize(self.db)
        with c.connect(self.db) as con:self.assertEqual(before,[tuple(r) for r in con.execute('SELECT * FROM conflict_field_reviews')])
        self.assertEqual(self.closure()['version'],0);self.submit()

    def test_late_received_feedback_and_void_keep_closed_and_mark_change(self):
        self.ready();self.attempt('delivered');self.submit();self.call('confirm_tracking_closure',self.cp('confirm'))
        n=self.detail()['notifications'][0]
        self.call('record_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'recipient_id':n['snapshot']['draft']['recipient']['id'],'received_at':'2026-11-03T10:00:00+08:00',
            'reporter':'合成联络员','method':'demo_worklog','source':'后补合成凭证','content':'后补收到',
            'actor':'登记人','checked':True})
        self.assertEqual(self.closure()['state'],'closed');self.assertTrue(self.closure()['evidence_changed_after_close'])
        n=self.detail()['notifications'][0]
        self.call('void_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'feedback_id':n['received_feedback'][0]['id'],'actor':'更正人','reason':'合成更正','checked':True})
        self.assertEqual(self.closure()['state'],'closed');self.assertTrue(self.closure()['evidence_changed_after_close'])

    def test_newer_observation_or_danger_time_requires_new_field(self):
        self.ready()
        self.call('review',self.review|{'expected_version':2,'facts':self.review['facts']|{'observed_at':'2026-11-03T10:10:00+08:00'}})
        with patch('conflict.now',return_value='2026-11-03T10:20:00+08:00'):
            self.call('record_field_review',self.field_payload(coverage='complete',personnel_threat='no_current_threat_reported',disposition='recommend_end',missing_information=''))
            with self.assertRaises(ApiError):self.submit()

    def test_later_danger_than_latest_registered_review_blocks_submission(self):
        self.ready()
        with patch('conflict.now',return_value='2026-11-03T10:20:00+08:00'):
            self.call('record_field_review',self.field_payload(started_at='2026-11-03T10:10:00+08:00',
                ended_at='2026-11-03T10:15:00+08:00',personnel_threat='reported_ongoing_danger'))
            self.call('record_field_review',self.field_payload(coverage='complete',personnel_threat='no_current_threat_reported',
                disposition='recommend_end',missing_information=''))
            with self.assertRaises(ApiError):self.submit()

    def test_old_observation_does_not_replace_new_field_closure_evidence(self):
        self.start()
        with patch('conflict.now',return_value='2026-11-03T10:40:00+08:00'):
            self.call('record_field_review',self.field_payload(started_at='2026-11-03T10:30:00+08:00',
                ended_at='2026-11-03T10:35:00+08:00',coverage='complete',personnel_threat='no_current_threat_reported',
                disposition='recommend_end',missing_information=''))
            self.call('submit_tracking_closure',self.cp(confirm_by='2026-11-03T10:50:00+08:00'))
            self.call('confirm_tracking_closure',self.cp('confirm'))
            self.assertEqual(self.closure()['state'],'closed')

    def test_received_feedback_void_invalidates_pending_proposal(self):
        self.ready();self.attempt('delivered')
        n=self.detail()['notifications'][0]
        self.call('record_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'recipient_id':n['snapshot']['draft']['recipient']['id'],'received_at':'2026-11-03T10:00:00+08:00',
            'reporter':'合成联络员','method':'demo_worklog','source':'合成凭证','content':'收到',
            'actor':'登记人','checked':True})
        self.assertEqual(self.closure()['unresolved_notifications'],[])
        self.submit();p=self.cp('confirm');n=self.detail()['notifications'][0]
        self.call('void_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'feedback_id':n['received_feedback'][0]['id'],'actor':'更正人','reason':'合成更正','checked':True})
        self.assertIn('notifications',self.closure()['changed_fields'])
        with self.assertRaises(ApiError):self.call('confirm_tracking_closure',p)


class ClosureHttpTests(test_conflict.HttpTests):
    def test_closure_routes_validate_without_real_publishing(self):
        for suffix in ('tracking-closure-proposals','tracking-closure-confirmations','tracking-closure-withdrawals','tracking-reopens'):
            self.assertEqual(self.http('POST','/api/conflict/observations/'+self.id+'/'+suffix,'{"expected_version":1}',
                {'Content-Type':'application/json','Idempotency-Key':'closure-http-key'})[0],422)


if __name__=='__main__':unittest.main()
