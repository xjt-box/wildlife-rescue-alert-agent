import unittest
from concurrent.futures import ThreadPoolExecutor

import test_tasks as task_tests
import test_server as storage_tests
from storage import connect, now


class HandoverTests(unittest.TestCase):
    setUp=task_tests.TaskTests.setUp
    tearDown=task_tests.TaskTests.tearDown
    start_server=task_tests.TaskTests.start_server
    stop_server=task_tests.TaskTests.stop_server
    request=task_tests.TaskTests.request
    ready_event=task_tests.TaskTests.ready_event
    draft=task_tests.TaskTests.draft
    action=task_tests.TaskTests.action
    detail=task_tests.TaskTests.detail

    def review_payload(self,version=1):
        payload=storage_tests.StorageSliceTests.review_payload(self,version)
        payload['verified_fields'].append('quantity')
        return payload

    def complete_task(self):
        self.ready_event();self.assertEqual(self.draft()[0],201)
        for version,action in enumerate(['confirm','accept','arrive','complete'],1):
            self.assertEqual(self.action(action,version)[0],201)

    def fields(self):
        return {'institution_id':'DEMO-I01','animal_description':'演示整批疑似鸟类','quantity':1,
                'received_at':now(),'sender':'演示队甲','receiver':'演示接收值班员','evidence_ref':'演示回执DEMO-001'}

    def create(self,fields=None,key='handover-create-001',**updates):
        payload={'expected_event_version':2,'expected_task_version':5,'fields':self.fields() if fields is None else fields,
                 'source':'演示队长与接收值班员回报','note':'登记本次整批交接草稿'}
        payload.update(updates)
        return self.request('POST','/api/v1/tasks/T000001/handovers',payload,key)

    def handover_action(self,action='confirm',version=1,key=None,**updates):
        payload={'action':action,'expected_handover_version':version,'expected_event_version':2,'expected_task_version':5,
                 'source':'演示双方接收回执，值班员核对','note':'核对整批动物、双方与凭证引用','object_verified':True,'receipt_verified':True}
        payload.update(updates)
        return self.request('POST','/api/v1/handovers/H000001/actions',payload,key or f'handover-{action}-{version}')

    def test_incomplete_draft_can_be_revised_then_confirmed_and_restarted(self):
        self.complete_task();empty={k:None for k in self.fields()}
        self.assertEqual(self.create(empty)[0],201)
        self.assertEqual(self.detail()['handover_summary']['status'],'pending')
        self.assertEqual(self.handover_action()[0],422)
        self.assertEqual(self.handover_action('revise',fields=self.fields())[0],201)
        self.assertEqual(self.handover_action(version=2)[0],201)
        self.stop_server();self.start_server()
        detail=self.detail();record=detail['handovers'][0]
        self.assertEqual(detail['handover_summary']['status'],'confirmed')
        self.assertEqual(record['institution_name'],'演示鸟类接收站')
        self.assertEqual(len(record['history']),3)
        self.assertIsNone(record['history'][0]['snapshot']['fields']['quantity'])
        self.assertEqual(record['fields']['receiver'],'演示接收值班员')
        self.assertFalse(record['evidence_file_uploaded']);self.assertFalse(record['external_receipt_verified'])
        self.assertEqual(detail['tasks'][0]['status'],'completed');self.assertEqual(detail['status'],'pending_verification')

    def test_task_must_be_completed_and_institution_must_be_valid(self):
        self.ready_event();self.draft()
        self.assertEqual(self.create(expected_task_version=1)[0],409)
        for version,action in enumerate(['confirm','accept','arrive','complete'],1):self.action(action,version)
        fields=self.fields();fields['institution_id']='DEMO-T01'
        self.assertEqual(self.create(fields)[0],422)
        fields['institution_id']='DEMO-I02';self.assertEqual(self.create(fields)[0],201)
        self.assertEqual(self.handover_action()[0],409)

    def test_confirm_requires_all_fields_and_two_explicit_checks(self):
        self.complete_task();self.create()
        for update in [{'object_verified':False},{'receipt_verified':False},{'receipt_verified':'true'},{'source':''},{'note':''}]:
            self.assertEqual(self.handover_action(**update)[0],422)
        self.assertEqual(self.detail()['handovers'][0]['status'],'pending')

    def test_unknown_and_partial_quantity_never_confirm_whole_batch(self):
        self.complete_task()
        fields=self.fields();fields['quantity']=2;self.create(fields)
        self.assertEqual(self.handover_action()[0],422)
        with connect(self.db) as con:
            con.execute("UPDATE fact_reviews SET verified_json='[\"location_label\",\"personnel_risk\"]'")
        self.handover_action('revise',fields=self.fields())
        self.assertEqual(self.handover_action(version=2)[0],422)

    def test_receiving_time_cannot_be_future_or_before_arrival(self):
        self.complete_task();fields=self.fields();fields['received_at']='2999-01-01T00:00:00+08:00'
        self.assertEqual(self.create(fields)[0],422)
        fields['received_at']='2020-01-01T00:00:00+08:00';self.create(fields)
        self.assertEqual(self.handover_action()[0],422)
        self.assertEqual(self.handover_action('revise',fields=self.fields())[0],201)
        self.assertEqual(self.handover_action(version=2)[0],201)

    def test_fact_changes_need_explicit_revised_basis(self):
        self.complete_task();self.create()
        changed=self.review_payload(2);changed['facts']['location_label']='演示更正地点'
        self.request('POST','/api/v1/events/E000001/reviews',changed,'facts-before-handover')
        self.assertEqual(self.handover_action(expected_event_version=3)[0],409)
        self.assertEqual(self.handover_action('revise',fields=self.fields(),expected_event_version=3)[0],201)
        self.assertEqual(self.handover_action(version=2,expected_event_version=3)[0],201)
        self.assertEqual(self.detail()['handovers'][0]['based_event_version'],3)
        # Historical confirmed receipts remain visible after a later correction.
        self.request('POST','/api/v1/events/E000001/reviews',self.review_payload(3),'facts-after-handover')
        self.assertTrue(self.detail()['handover_summary']['record']['facts_stale'])

    def test_idempotent_replay_returns_original_even_after_confirmation(self):
        self.complete_task();fields=self.fields();first=self.create(fields)[1]['data']
        self.assertTrue(self.create(fields)[1]['replayed'])
        confirmed=self.handover_action()[1]['data']
        self.assertEqual(self.create(fields)[1]['data'],first)
        self.assertEqual(self.handover_action()[1]['data'],confirmed)
        self.assertTrue(self.handover_action()[1]['replayed'])
        self.assertEqual(self.handover_action(note='不同内容')[0],409)
        fields['receiver']='其他接收人';self.assertEqual(self.create(fields)[0],409)

    def test_concurrent_creation_and_confirmation_deduplicate(self):
        self.complete_task();fields=self.fields()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda key:self.create(fields,key),['handover-parallel-a','handover-parallel-b']))
        self.assertEqual(sorted(r[0] for r in results),[201,409])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.handover_action(),range(2)))
        self.assertEqual(sorted(r[0] for r in results),[200,201])
        self.assertEqual(len(self.detail()['handovers']),1)

    def test_void_preserves_confirmation_history_and_allows_replacement(self):
        self.complete_task();self.create();self.handover_action()
        self.assertEqual(self.handover_action('revise',2,fields=self.fields())[0],409)
        self.assertEqual(self.handover_action('void',2,note='接收方标识录入错误，按原回执纠错')[0],201)
        detail=self.detail();self.assertEqual(detail['handover_summary']['status'],'unknown')
        self.assertEqual(detail['handovers'][0]['history'][1]['snapshot']['status'],'confirmed')
        self.assertEqual(self.create(key='replacement-handover')[0],201)
        self.assertEqual(self.handover_action('void',3)[0],409)

    def test_action_audit_failure_rolls_back_confirmation(self):
        self.complete_task();self.create()
        with connect(self.db) as con:con.execute("CREATE TRIGGER reject_handover_audit BEFORE INSERT ON audit_entries BEGIN SELECT RAISE(ABORT,'fault'); END")
        self.assertEqual(self.handover_action()[0],503)
        record=self.detail()['handovers'][0]
        self.assertEqual(record['status'],'pending');self.assertEqual(record['record_version'],1);self.assertEqual(len(record['history']),1)

    def test_version_invalid_fields_unknown_objects_and_foreign_origin(self):
        self.complete_task();self.create()
        self.assertEqual(self.handover_action(expected_handover_version=8)[0],409)
        self.assertEqual(self.handover_action(expected_task_version=4)[0],409)
        self.assertEqual(self.request('GET','/api/v1/events/E999999/handovers')[0],404)
        self.assertEqual(self.request('POST','/api/v1/tasks/T000001/handovers',{},extra_headers={'Origin':'https://example.org'})[0],403)
        for quantity in [True,0,1.5,1000]:
            fields=self.fields();fields['quantity']=quantity
            self.assertEqual(self.create(fields,key=f'bad-quantity-{quantity}')[0],422)
        self.assertEqual(len(self.detail()['handovers']),1)


if __name__=='__main__':unittest.main(verbosity=2)
