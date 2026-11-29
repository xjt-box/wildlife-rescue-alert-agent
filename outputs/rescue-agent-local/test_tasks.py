import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import test_server as storage_tests
from storage import CN, connect, now


class TaskTests(unittest.TestCase):
    setUp = storage_tests.StorageSliceTests.setUp
    tearDown = storage_tests.StorageSliceTests.tearDown
    start_server = storage_tests.StorageSliceTests.start_server
    stop_server = storage_tests.StorageSliceTests.stop_server
    request = storage_tests.StorageSliceTests.request
    review_payload = storage_tests.StorageSliceTests.review_payload

    def ready_event(self, key='event-task-001'):
        result = self.request('POST','/api/v1/events',{'description':'演示受伤鸟类，需专业核查'},key)[1]['data']
        public_id = result['public_id']
        status, _ = self.request('POST',f'/api/v1/events/{public_id}/reviews',self.review_payload(),key+'-review')
        self.assertEqual(status,201)
        return public_id

    def draft(self, event='E000001', key='task-draft-001', **updates):
        payload={'team_id':'DEMO-T01','category':'birds','content':'到演示东门开展现场专业核查并回报需求','expected_event_version':2}
        payload.update(updates)
        return self.request('POST',f'/api/v1/events/{event}/tasks',payload,key)

    def action(self, action, version, key=None, task='T000001', **updates):
        payload={'action':action,'expected_task_version':version,'expected_event_version':2,
                 'source':'演示队长电话，值班员核对','note':'演示回报及操作依据','happened_at':now(),'verified':True}
        payload.update(updates)
        return self.request('POST',f'/api/v1/tasks/{task}/actions',payload,key or f'task-action-{action}-{version:03d}')

    def detail(self,event='E000001'):
        return self.request('GET',f'/api/v1/events/{event}')[1]['data']

    def test_full_lifecycle_persists_history_and_releases_without_handover(self):
        self.ready_event();status,draft=self.draft();self.assertEqual(status,201)
        self.assertFalse(draft['data']['resource_reserved'])
        for version,action,state in [(1,'confirm','pending_acceptance'),(2,'accept','accepted'),(3,'arrive','on_site'),(4,'complete','completed')]:
            status,body=self.action(action,version)
            self.assertEqual(status,201);self.assertEqual(body['data']['status'],state)
            self.assertFalse(body['data']['external_notification_sent'])
        self.stop_server();self.start_server()
        task=self.detail()['tasks'][0]
        self.assertEqual(task['record_version'],5);self.assertEqual(len(task['history']),5)
        self.assertFalse(task['resource_reserved']);self.assertEqual(self.detail()['record_version'],2)
        self.assertEqual(self.detail()['status'],'pending_verification')
        self.assertEqual(self.draft(key='next-task-draft')[0],201)

    def test_two_drafts_do_not_reserve_but_concurrent_confirmation_reserves_once(self):
        self.ready_event();self.ready_event('event-task-002')
        self.assertEqual(self.draft()[0],201)
        self.assertEqual(self.draft('E000002','task-draft-002')[0],201)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda item:self.action('confirm',1,key=item[0],task=item[1]), [('task-confirm-001','T000001'),('task-confirm-002','T000002')]))
        self.assertEqual(sorted(r[0] for r in results),[201,409])
        with connect(self.db) as con:
            self.assertEqual(con.execute("SELECT count(*) FROM tasks WHERE status='pending_acceptance'").fetchone()[0],1)

    def test_no_second_open_task_per_event(self):
        self.ready_event();self.draft()
        self.assertEqual(self.draft(key='different-task-draft')[0],409)
        self.assertEqual(len(self.detail()['tasks']),1)

    def test_idempotent_draft_and_action_return_original_receipt(self):
        self.ready_event();first=self.draft()[1]['data']
        self.assertTrue(self.draft()[1]['replayed'])
        stamp=now()
        confirmed=self.action('confirm',1,happened_at=stamp)[1]['data'];self.action('accept',2)
        status,replay=self.action('confirm',1,happened_at=stamp)
        self.assertEqual(status,200)
        self.assertTrue(replay['replayed']);self.assertEqual(replay['data'],confirmed)
        self.assertEqual(self.draft()[1]['data'],first)
        self.assertEqual(self.draft(content='更改同一次请求内容')[0],409)
        self.assertEqual(self.action('confirm',1,note='不同的说明')[0],409)

    def test_invalid_resource_and_unverified_event_block_draft(self):
        self.ready_event()
        for i,team in enumerate(['DEMO-T02','DEMO-T03','DEMO-T04','DEMO-I01','NOT-EXIST']):
            self.assertIn(self.draft(key=f'invalid-team-{i}',team_id=team)[0],(409,422))
        status,event=self.request('POST','/api/v1/events',{'description':'未知地点'},'unknown-event-002')
        self.assertEqual(self.draft(event['data']['public_id'],'unknown-draft-002',expected_event_version=1)[0],409)
        self.assertEqual(self.draft(category='reptiles')[0],422)
        self.assertEqual(self.detail()['tasks'],[])

    def test_confirmation_rechecks_stale_and_busy_resource(self):
        self.ready_event();self.draft()
        with connect(self.db) as con:
            con.execute("UPDATE demo_resources SET observed_at='2020-01-01T00:00:00+08:00' WHERE resource_id='DEMO-T01'")
        self.assertEqual(self.action('confirm',1)[0],409)
        self.assertEqual(self.detail()['tasks'][0]['status'],'draft')

    def test_illegal_order_does_not_change_task(self):
        self.ready_event();self.draft()
        for action in ['accept','arrive','complete','reject','stop_confirmed']:
            self.assertEqual(self.action(action,1)[0],409)
        self.action('confirm',1)
        self.assertEqual(self.action('arrive',2)[0],409)
        self.assertEqual(self.action('complete',2)[0],409)
        self.assertEqual(self.detail()['tasks'][0]['record_version'],2)

    def test_external_progress_requires_source_verified_and_valid_time(self):
        self.ready_event();self.draft();self.action('confirm',1)
        for update in [{'source':''},{'note':''},{'verified':False},{'verified':'yes'},
                       {'happened_at':'2999-01-01T00:00:00+08:00'}, {'happened_at':'2026-01-01'},
                       {'happened_at':'2020-01-01T00:00:00+08:00'}]:
            self.assertEqual(self.action('accept',2,**update)[0],422)
        self.assertEqual(len(self.detail()['tasks'][0]['history']),2)

    def test_fact_change_blocks_confirm_but_cancel_still_allowed(self):
        self.ready_event();self.draft()
        changed=self.review_payload(2);changed['facts']['location_label']='演示新地点'
        self.request('POST','/api/v1/events/E000001/reviews',changed,'changed-facts-002')
        self.assertTrue(self.detail()['tasks'][0]['facts_stale'])
        self.assertEqual(self.action('confirm',1,expected_event_version=3)[0],409)
        self.assertEqual(self.action('cancel',1,expected_event_version=2)[0],201)
        self.assertEqual(self.draft(key='new-facts-draft',expected_event_version=3)[0],201)

    def test_fact_change_during_execution_requires_stop(self):
        self.ready_event();self.draft();self.action('confirm',1);self.action('accept',2)
        self.request('POST','/api/v1/events/E000001/reviews',self.review_payload(2),'facts-during-execution')
        self.assertEqual(self.action('arrive',3,expected_event_version=3)[0],409)
        result=self.action('cancel',3,expected_event_version=3)[1]['data']
        self.assertEqual(result['status'],'cancellation_pending');self.assertTrue(result['resource_reserved'])
        result=self.action('stop_confirmed',4,expected_event_version=3)[1]['data']
        self.assertFalse(result['resource_reserved']);self.assertEqual(result['status'],'cancelled')

    def test_reject_or_preacceptance_cancel_releases_resource(self):
        self.ready_event();self.draft();self.action('confirm',1)
        self.assertFalse(self.action('reject',2)[1]['data']['resource_reserved'])
        self.draft(key='draft-after-reject');self.action('confirm',1,task='T000002',key='confirm-second-task')
        self.assertFalse(self.action('cancel',2,task='T000002')[1]['data']['resource_reserved'])

    def test_version_conflicts_and_concurrent_action_dedup(self):
        self.ready_event();self.draft()
        stamp=now()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.action('confirm',1,happened_at=stamp),range(2)))
        self.assertEqual(sorted(r[0] for r in results),[200,201])
        self.assertEqual(self.action('accept',1)[0],409)
        self.assertEqual(len(self.detail()['tasks'][0]['history']),2)

    def test_audit_failure_rolls_back_task_confirmation_and_reservation(self):
        self.ready_event();self.draft()
        with connect(self.db) as con:
            con.execute("CREATE TRIGGER reject_task_audit BEFORE INSERT ON audit_entries BEGIN SELECT RAISE(ABORT,'fault'); END")
        self.assertEqual(self.action('confirm',1)[0],503)
        task=self.detail()['tasks'][0]
        self.assertEqual(task['record_version'],1);self.assertFalse(task['resource_reserved']);self.assertEqual(len(task['history']),1)

    def test_resource_query_explains_task_occupancy(self):
        self.ready_event();self.draft();self.action('confirm',1)
        resources=self.request('GET','/api/v1/events/E000001/resources?category=birds')[1]['data']
        team=next(r for r in resources['items'] if r['resource_id']=='DEMO-T01')
        self.assertFalse(team['eligible']);self.assertTrue(any('T000001' in reason for reason in team['reasons']))

    def test_task_routes_reject_foreign_origin_and_unknown_objects(self):
        self.ready_event()
        payload={'team_id':'DEMO-T01','category':'birds','content':'演示任务','expected_event_version':2}
        self.assertEqual(self.request('POST','/api/v1/events/E000001/tasks',payload,extra_headers={'Origin':'https://example.org'})[0],403)
        self.assertEqual(self.request('GET','/api/v1/events/E999999/tasks')[0],404)
        self.assertEqual(self.action('confirm',1,task='T999999')[0],404)


if __name__=='__main__':
    unittest.main(verbosity=2)
