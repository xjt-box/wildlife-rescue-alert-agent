import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import conflict as c
import test_conflict
import test_notifications as tn
from storage import ApiError


class FieldTests(unittest.TestCase):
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

    def track_payload(self):
        return {'expected_version':self.detail()['record_version'],'actor':'演示值班人','responsible':'演示复核责任人',
                'next_review_at':'2026-11-03T11:00:00+08:00','reason':'有来源跟踪','checked':True,
                'area_id':c.AREA['id'],'area_version':c.AREA['record_version'],
                'notification_ids':[n['id'] for n in self.detail()['notifications']]}

    def start(self):
        self.reviewed();self.confirm();self.call('create_tracking',self.track_payload())

    def field_payload(self, **changes):
        return {'expected_version':self.detail()['record_version'],'expected_tracking_version':self.detail()['tracking']['version'],
                'actor':'登记人','responsible':'后续责任人','next_review_at':'2026-11-03T11:00:00+08:00','reason':'继续观察','checked':True,
                'started_at':'2026-11-03T10:00:00+08:00','ended_at':'2026-11-03T10:00:00+08:00','reviewer':'核查人',
                'source':'合成巡护引用','method':'人工巡护演练','coverage':'partial','coverage_note':'演示村东侧',
                'uncovered_note':'西侧未覆盖','personnel_threat':'unknown','conclusion':'尚待补充','record':'合成现场原文 <script>test</script>',
                'disposition':'needs_information','missing_information':'西侧巡护来源',**changes}

    def test_manual_tracking_unique_and_partial_evidence_preserved(self):
        self.start();before=self.detail()
        self.call('record_field_review',self.field_payload())
        value=self.detail();t=value['tracking']
        self.assertEqual(t['status'],'tracking');self.assertFalse(t['closure_enabled']);self.assertEqual(t['version'],2)
        self.assertEqual(t['reviews'][0]['payload']['coverage'],'partial')
        self.assertEqual(t['reviews'][0]['basis']['notifications'],before['notifications'])
        self.assertEqual(value['facts'],before['facts']);self.assertEqual(value['notifications'],before['notifications'])
        with self.assertRaises(ApiError):self.call('create_tracking',self.track_payload())

    def test_requires_notification_scope_and_valid_deadline(self):
        with self.assertRaises(ApiError):self.call('create_tracking',self.track_payload())
        self.reviewed();self.confirm()
        for changes in ({'notification_ids':[]},{'notification_ids':[True]},{'notification_ids':[999]},
                        {'area_version':True},{'area_id':'OTHER'},{'checked':False},{'responsible':' '},
                        {'next_review_at':'2026-11-03T10:00:00+08:00'},{'next_review_at':'2026-11-03T11:00:00'}, {'send':True}):
            with self.subTest(changes=changes),self.assertRaises(ApiError):
                self.call('create_tracking',self.track_payload()|changes)

    def test_failure_unknown_and_delivered_can_track_without_changing_channel(self):
        self.reviewed();self.confirm()
        self.attempt('failed');self.call('create_tracking',self.track_payload())
        self.attempt('unknown_delivered')
        before=self.detail()['notifications']
        self.call('record_field_review',self.field_payload())
        self.assertEqual(self.detail()['notifications'],before)
        self.assertEqual(self.detail()['tracking']['notifications'][0]['status'],'unknown')

    def test_overdue_is_readonly_and_review_can_refresh_human_deadline(self):
        self.start()
        with patch('conflict.now',return_value='2026-11-03T11:00:00+08:00'):
            self.assertTrue(self.detail()['tracking']['overdue'])
            self.assertEqual(self.detail()['tracking']['status'],'tracking')
            self.call('record_field_review',self.field_payload(next_review_at='2026-11-03T12:00:00+08:00'))
            self.assertFalse(self.detail()['tracking']['overdue'])
        self.assertEqual(len(self.detail()['tracking']['reviews']),1)

    def test_invalid_times_enums_and_missing_evidence_rejected(self):
        self.start()
        for changes in ({'started_at':'2026-11-03T09:59:59+08:00'},{'ended_at':'2026-11-03T09:59:59+08:00'},
                        {'ended_at':'2026-11-03T10:00:01+08:00'},{'started_at':None},{'coverage':[]},
                        {'uncovered_note':''},{'missing_information':''},{'source':' '},{'method':' '},
                        {'record':'x'*2001},{'reviewer':' '},{'checked':1},{'expected_tracking_version':True},
                        {'personnel_threat':'safe'},{'disposition':'end_now'},{'conclusion':' '}):
            with self.subTest(changes=changes),self.assertRaises(ApiError):self.call('record_field_review',self.field_payload(**changes))
        self.assertEqual(self.detail()['tracking']['reviews'],[])

    def test_recommend_end_only_opinion_urgent_and_prior_records_retained(self):
        self.start()
        self.call('record_field_review',self.field_payload(personnel_threat='reported_ongoing_danger',disposition='recommend_end'))
        t=self.detail()['tracking'];self.assertTrue(t['latest_urgent']);self.assertFalse(t['closure_enabled'])
        self.call('record_field_review',self.field_payload(coverage='complete',uncovered_note='',personnel_threat='no_current_threat_reported',disposition='continue_tracking',missing_information=''))
        t=self.detail()['tracking'];self.assertEqual(len(t['reviews']),2);self.assertFalse(t['latest_urgent'])
        self.assertEqual(t['reviews'][1]['payload']['personnel_threat'],'reported_ongoing_danger')

    def test_area_change_blocks_silent_range_reuse(self):
        self.start()
        with patch('conflict.AREA',c.AREA|{'record_version':2}):
            self.assertTrue(self.detail()['tracking']['area_stale'])
            with self.assertRaises(ApiError):self.call('record_field_review',self.field_payload())

    def test_new_notice_is_visible_and_next_review_freezes_updated_scope(self):
        self.start()
        self.call('revise_draft',self.payload(content='新稿',editor='甲',reason='乙'));self.call('review_draft',self.approve());self.confirm()
        t=self.detail()['tracking'];self.assertEqual(len(t['added_notification_ids']),1)
        self.call('record_field_review',self.field_payload())
        t=self.detail()['tracking'];self.assertEqual(len(t['initial']['notifications']),1)
        self.assertEqual(len(t['reviews'][0]['basis']['notifications']),2)

    def test_idempotency_concurrent_tracking_and_review(self):
        self.reviewed();self.confirm()
        def run(action,payload):
            def submit(i):
                try:
                    c.perform(self.db,action,self.id,payload,action+'-parallel-'+str(i),'REQ_parallel');return 'saved'
                except ApiError as exc:return exc.code
            with ThreadPoolExecutor(max_workers=2) as pool:return list(pool.map(submit,[1,2]))
        self.assertCountEqual(run('create_tracking',self.track_payload()),['saved','TRACKING_EXISTS'])
        payload=self.field_payload();result=run('record_field_review',payload)
        self.assertCountEqual(result,['saved','TRACKING_VERSION_CONFLICT'])
        key='record_field_review-parallel-'+str(result.index('saved')+1)
        _,replayed=self.call('record_field_review',payload,key);self.assertTrue(replayed)
        with self.assertRaises(ApiError):self.call('record_field_review',payload|{'reason':'更改'},key)
        self.assertEqual(len(self.detail()['tracking']['reviews']),1)

    def test_cross_observation_cannot_borrow_tracking_or_notification_scope(self):
        self.start()
        original_id=self.id
        before=self.detail()['tracking']
        foreign_payload=self.track_payload()
        field_payload=self.field_payload()
        other,_=self.call('create',{'description':'另一合成观测','source_type':'patrol',
                                  'source_record_id':'OTHER-FIELD','observed_at':'2026-11-03T09:50:00+08:00',
                                  'personnel_threat':'unknown'})
        self.id=other['public_id']
        for action,payload in [('create_tracking',foreign_payload),('record_field_review',field_payload)]:
            with self.subTest(action=action),self.assertRaises(ApiError):
                self.call(action,payload|{'expected_version':1})
        self.assertIsNone(self.detail()['tracking'])
        self.id=original_id
        self.assertEqual(self.detail()['tracking'],before)

    def test_nine_table_upgrade_preserves_original_rows(self):
        self.reviewed();self.confirm()
        with c.connect(self.db) as con:
            con.execute('DROP TABLE conflict_tracking_actions');con.execute('DROP TABLE conflict_field_reviews');con.execute('DROP TABLE conflict_tracking')
            before=[tuple(row) for row in con.execute('SELECT * FROM conflict_notifications')]
        c.initialize(self.db);c.initialize(self.db)
        with c.connect(self.db) as con:self.assertEqual(before,[tuple(row) for row in con.execute('SELECT * FROM conflict_notifications')])
        self.call('create_tracking',self.track_payload())


class FieldHttpTests(test_conflict.HttpTests):
    def test_tracking_routes_validated_closure_not_available(self):
        prefix='/api/conflict/observations/'+self.id
        headers={'Content-Type':'application/json','Idempotency-Key':'field-http-key'}
        self.assertEqual(self.http('POST',prefix+'/tracking','{"expected_version":1}',headers)[0],422)
        self.assertEqual(self.http('POST',prefix+'/field-reviews','{"expected_version":1}',headers)[0],422)
        for suffix in ('close','closure-confirmations','publish','send'):
            self.assertEqual(self.http('POST',prefix+'/'+suffix,'{}',headers)[0],404)


if __name__=='__main__':unittest.main()
