import http.client
import unittest
from concurrent.futures import ThreadPoolExecutor

import test_handovers as h
from storage import connect, now


class ClosureTests(unittest.TestCase):
    setUp=h.HandoverTests.setUp
    tearDown=h.HandoverTests.tearDown
    start_server=h.HandoverTests.start_server
    stop_server=h.HandoverTests.stop_server
    request=h.HandoverTests.request
    ready_event=h.HandoverTests.ready_event
    draft=h.HandoverTests.draft
    action=h.HandoverTests.action
    detail=h.HandoverTests.detail
    complete_task=h.HandoverTests.complete_task
    fields=h.HandoverTests.fields
    create=h.HandoverTests.create
    handover_action=h.HandoverTests.handover_action

    def review_payload(self,version=1):
        payload=h.HandoverTests.review_payload(self,version)
        payload['facts']['observed_at']=now()
        payload['verified_fields']=['location_label','observed_at','animal_description','quantity','personnel_risk']
        return payload

    def submit(self,key='closure-submit-001',**updates):
        payload={'expected_event_version':2,'fields':{'branch':'not_found','task_id':'T000001',
                 'finding':'演示现场巡查未找到原报告动物','evidence_ref':'演示巡查记录DEMO-01',
                 'followup':'由演示巡护员继续巡查，发现后再次接报','responsible':'演示巡护站'},
                 'source':'演示队长现场回报，值班员核对','note':'仅结束本次协调，保留后续责任'}
        payload.update(updates)
        return self.request('POST','/api/v1/events/E000001/closures',payload,key)

    def closure_action(self,action='confirm',version=1,key=None,**updates):
        payload={'action':action,'expected_closure_version':version,'expected_event_version':2,
                 'source':'演示现场记录和后续责任核对','note':'依据已核对，明确本次协调责任',
                 'outcome_verified':True,'followup_verified':True}
        payload.update(updates)
        return self.request('POST','/api/v1/closures/C000001/actions',payload,key or 'closure-'+action+'-'+str(version))

    def test_non_handover_review_confirmation_restart_and_history(self):
        self.complete_task();self.assertEqual(self.submit()[0],201)
        self.assertEqual(self.detail()['coordination']['status'],'pending_review')
        self.assertEqual(self.closure_action()[0],201)
        self.stop_server();self.start_server()
        detail=self.detail();record=detail['coordination']['records'][0]
        self.assertEqual(detail['coordination']['status'],'closed')
        self.assertEqual(len(record['history']),2)
        self.assertFalse(record['animal_recovered_inferred']);self.assertFalse(record['external_notification_sent'])
        self.assertEqual(detail['reports'][0]['raw_text'],'演示受伤鸟类，需专业核查')
        self.assertEqual(detail['status'],'pending_verification')
        self.assertEqual(self.request('GET','/api/v1/events')[1]['data']['items'][0]['coordination_status'],'closed')

    def test_transferred_requires_current_confirmed_receipt_and_task_match(self):
        self.complete_task();fields=self.submit()[1]['data']['fields'];self.closure_action('withdraw')
        fields['branch']='transferred'
        self.assertEqual(self.submit('missing-handover',fields=fields)[0],422)
        self.create();self.handover_action()
        self.draft(key='second-completed-task')
        for version,action in enumerate(['confirm','accept','arrive','complete'],1):
            self.assertEqual(self.action(action,version,task='T000002',key='second-'+action)[0],201)
        self.assertEqual(self.submit('wrong-task-handover',fields={**fields,'task_id':'T000002'})[0],422)
        status,submitted=self.submit('valid-handover',fields=fields)
        self.assertEqual(status,201)
        cid=submitted['data']['public_id']
        payload={'action':'confirm','expected_closure_version':1,'expected_event_version':2,
                 'source':'演示接收回执及责任核对','note':'接收站继续治疗，不等于动物康复',
                 'outcome_verified':True,'followup_verified':True}
        self.assertEqual(self.request('POST',f'/api/v1/closures/{cid}/actions',payload,'transfer-closure-confirm')[0],201)
        self.assertEqual(self.detail()['coordination']['status'],'closed')

    def test_missing_facts_safety_and_no_completed_task_block(self):
        self.ready_event();self.draft()
        self.assertEqual(self.submit()[0],422)
        for version,action in enumerate(['confirm','accept','arrive','complete'],1): self.action(action,version)
        changed=self.review_payload(2);changed['facts']['personnel_risk']='possible_danger'
        self.request('POST','/api/v1/events/E000001/reviews',changed,'danger-review')
        self.assertEqual(self.submit(expected_event_version=3)[0],422)
        changed=self.review_payload(3);changed['verified_fields']=['quantity']
        self.request('POST','/api/v1/events/E000001/reviews',changed,'incomplete-review')
        status,result=self.submit(expected_event_version=4)
        self.assertEqual(status,422);self.assertIn('地点',result['error']['message'])

    def test_open_task_including_draft_prevents_closure(self):
        self.complete_task();self.draft(key='second-task-draft')
        status,body=self.submit();self.assertEqual(status,422);self.assertIn('未结束任务',body['error']['message'])

    def test_handover_draft_and_confirmed_handover_block_non_transfer_branch(self):
        self.complete_task();self.create()
        self.assertEqual(self.submit()[0],422)
        self.handover_action()
        self.assertEqual(self.submit()[0],422)

    def test_professional_no_rescue_branch_and_required_manual_fields(self):
        self.complete_task();fields=self.submit()[1]['data']['fields'];self.closure_action('withdraw')
        fields['branch']='no_rescue_needed';fields['finding']='演示专业人员现场意见认为无需救护'
        for key in ['finding','evidence_ref','followup','responsible']:
            self.assertEqual(self.submit('missing-'+key,fields={**fields,key:' '})[0],422)
        self.assertEqual(self.submit('professional-conclusion',fields=fields)[0],201)

    def test_responsible_validation_uses_visible_chinese_field_name_and_limit(self):
        self.complete_task()
        fields=self.submit()[1]['data']['fields']
        status,body=self.submit('long-responsible',fields={**fields,'responsible':'责'*101})
        self.assertEqual(status,422)
        self.assertIn('后续责任人／单位',body['error']['message'])
        self.assertIn('最多100字',body['error']['message'])
        self.assertNotIn('responsible',body['error']['message'])

        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        try:
            connection.request('GET','/')
            response=connection.getresponse();status=response.status;html=response.read().decode('utf-8')
        finally:
            connection.close()
        self.assertEqual(status,200)
        self.assertIn('后续责任人／单位（最多100字）',html)

    def test_confirm_checks_declarations_and_stale_fact_basis(self):
        self.complete_task();self.submit()
        for update in [{'outcome_verified':False},{'followup_verified':False},{'outcome_verified':'true'}]:
            self.assertEqual(self.closure_action(**update)[0],422)
        self.request('POST','/api/v1/events/E000001/reviews',self.review_payload(2),'changed-after-review')
        self.assertTrue(self.detail()['coordination']['records'][0]['basis_stale'])
        self.assertEqual(self.closure_action(expected_event_version=3)[0],409)
        self.assertEqual(self.closure_action('withdraw',expected_event_version=3)[0],201)
        self.assertEqual(self.submit('refreshed-submit',expected_event_version=3)[0],201)

    def test_task_change_invalidates_review_even_after_cancel(self):
        self.complete_task();self.submit();self.draft(key='new-task-after-review')
        self.action('cancel',1,key='cancel-new-task',task='T000002')
        self.assertEqual(self.closure_action()[0],409)
        self.assertTrue(self.detail()['coordination']['records'][0]['basis_stale'])

    def test_handover_change_invalidates_pending_review(self):
        self.complete_task();self.create();self.handover_action()
        fields={'branch':'transferred','task_id':'T000001','finding':'演示整批交接完成','evidence_ref':'DEMO-01','followup':'接收站继续治疗','responsible':'演示接收站'}
        self.submit(fields=fields);self.handover_action('void',2,note='接收依据需更正')
        self.assertEqual(self.closure_action()[0],409)

    def test_closed_event_guards_all_writes_then_reopen_preserves_history(self):
        self.complete_task();self.create();self.handover_action()
        fields={'branch':'transferred','task_id':'T000001','finding':'演示整批交接完成','evidence_ref':'DEMO-01','followup':'接收站继续治疗','responsible':'演示接收站'}
        self.submit(fields=fields);self.closure_action()
        attempts=[self.request('POST','/api/v1/events/E000001/reviews',self.review_payload(2),'closed-review'),
                  self.draft(key='closed-new-task'),self.create(key='closed-new-handover'),self.handover_action('void',2)]
        for status,result in attempts:
            self.assertEqual(status,409);self.assertEqual(result['error']['code'],'EVENT_CLOSED')
        self.assertEqual(self.closure_action('reopen',2,note=' ')[0],422)
        self.assertEqual(self.closure_action('reopen',2,note='回执接收方需更正，重新处理')[0],201)
        self.assertEqual(self.handover_action('void',2)[0],201)
        record=self.detail()['coordination']['records'][0]
        self.assertEqual(record['status'],'reopened');self.assertEqual(record['history'][1]['snapshot']['status'],'confirmed')
        self.assertEqual(self.detail()['coordination']['status'],'open')

    def test_idempotent_original_receipt_and_conflicting_payload(self):
        self.complete_task();first=self.submit()[1]['data'];self.closure_action()
        self.assertEqual(self.submit()[1]['data'],first)
        self.assertTrue(self.closure_action()[1]['replayed'])
        self.assertEqual(self.closure_action(note='另一份内容')[0],409)
        self.assertEqual(self.submit(note='另一份内容')[0],409)

    def test_concurrent_submissions_and_confirmations(self):
        self.complete_task()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda key:self.submit(key),['closure-concurrent-a','closure-concurrent-b']))
        self.assertEqual(sorted(r[0] for r in results),[201,409])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.closure_action(),range(2)))
        self.assertEqual(sorted(r[0] for r in results),[200,201])

    def test_audit_fault_rolls_back_submit_and_confirm(self):
        self.complete_task()
        with connect(self.db) as con: con.execute("CREATE TRIGGER reject_closure_audit BEFORE INSERT ON audit_entries BEGIN SELECT RAISE(ABORT,'fault'); END")
        self.assertEqual(self.submit()[0],503);self.assertEqual(self.detail()['coordination']['records'],[])
        with connect(self.db) as con: con.execute('DROP TRIGGER reject_closure_audit')
        self.assertEqual(self.submit()[0],201)
        with connect(self.db) as con: con.execute("CREATE TRIGGER reject_closure_audit BEFORE INSERT ON audit_entries BEGIN SELECT RAISE(ABORT,'fault'); END")
        self.assertEqual(self.closure_action()[0],503)
        record=self.detail()['coordination']['records'][0]
        self.assertEqual(record['status'],'pending');self.assertEqual(len(record['history']),1)

    def test_versions_validation_unknown_objects_and_origin(self):
        self.complete_task();self.submit()
        self.assertEqual(self.closure_action(expected_closure_version=99)[0],409)
        self.assertEqual(self.closure_action(expected_event_version=True)[0],422)
        self.assertEqual(self.request('GET','/api/v1/events/E999999/closure-check?branch=not_found')[0],404)
        self.assertEqual(self.request('POST','/api/v1/closures/C999999/actions',{},extra_headers={'Origin':'https://example.org'})[0],403)
        self.assertEqual(self.request('GET','/api/v1/events/E000001/closure-check?branch=not_found&task_id=T999999')[1]['data']['eligible'],False)


if __name__=='__main__': unittest.main(verbosity=2)
