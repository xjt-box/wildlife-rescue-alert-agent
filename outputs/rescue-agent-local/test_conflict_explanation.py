import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import conflict as c
import conflict_demo
from conflict_explanation import explain
from storage import ApiError
import test_tracking_closures as tc
import test_conflict


def snapshot(db):
    with c.connect(db) as con:
        return {r[0]: [tuple(row) for row in con.execute('SELECT * FROM "' + r[0] + '" ORDER BY rowid')]
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


class ExplanationTests(unittest.TestCase):
    setUp = tc.ClosureTests.setUp
    call = tc.ClosureTests.call
    detail = tc.ClosureTests.detail
    payload = tc.ClosureTests.payload
    create = tc.ClosureTests.create
    approve = tc.ClosureTests.approve
    reviewed = tc.ClosureTests.reviewed
    confirm = tc.ClosureTests.confirm
    action = tc.ClosureTests.action
    attempt = tc.ClosureTests.attempt
    track_payload = tc.ClosureTests.track_payload
    start = tc.ClosureTests.start
    field_payload = tc.ClosureTests.field_payload
    ready = tc.ClosureTests.ready
    closure = tc.ClosureTests.closure
    cp = tc.ClosureTests.cp
    submit = tc.ClosureTests.submit

    def read(self, question='closure', public_id=None):
        with c.connect(self.db) as con:
            con.execute('BEGIN')
            return explain(con, public_id or self.id, question)

    def test_three_questions_cited_and_all_rows_unchanged(self):
        self.ready();before=snapshot(self.db)
        for question in ('progress','closure','evidence'):
            value=self.read(question)
            self.assertEqual(value['public_id'],self.id);self.assertEqual(value['question'],question)
            self.assertTrue(value['read_only']);self.assertFalse(value['model_connected'])
            self.assertEqual(value['origin'],'local_rules');self.assertTrue(value['citations'])
            self.assertTrue(all(r['source'] and r['view'] for r in value['citations']))
        self.assertEqual(snapshot(self.db),before)

    def test_only_received_cannot_mean_ready_to_close(self):
        self.start();value=self.read()
        self.assertTrue(any('尚无现场复核' in line for line in value['lines']))
        self.assertTrue(any('未完成通知' in line for line in value['lines']))
        self.assertIn('现场安全',value['boundary'])

    def test_pending_expiry_and_closed_reopen_are_current(self):
        self.ready();self.submit()
        self.assertTrue(any('待确认' in line for line in self.read()['lines']))
        with patch('conflict.now',return_value='2026-11-03T10:30:00+08:00'):
            self.assertTrue(any('最晚确认时点' in line and '不能确认' in line for line in self.read()['lines']))
        self.call('confirm_tracking_closure',self.cp('confirm'))
        self.assertTrue(any('已结束' in line for line in self.read()['lines']))
        self.call('reopen_tracking',self.cp('reopen'))
        self.assertTrue(any('重新打开后需补充' in line for line in self.read()['lines']))

    def test_later_danger_blocker_shared_with_actual_submission(self):
        self.ready()
        with patch('conflict.now',return_value='2026-11-03T10:20:00+08:00'):
            self.call('record_field_review',self.field_payload(started_at='2026-11-03T10:10:00+08:00',ended_at='2026-11-03T10:15:00+08:00',personnel_threat='reported_ongoing_danger'))
            self.call('record_field_review',self.field_payload(coverage='complete',personnel_threat='no_current_threat_reported',disposition='recommend_end',missing_information=''))
            self.assertFalse(self.closure()['can_submit'])
            self.assertTrue(any('晚于本次复核的危险记录' in line for line in self.read()['lines']))
            with self.assertRaises(ApiError):self.submit()

    def test_urgent_and_area_changes_not_silent_safe(self):
        self.ready()
        self.call('record_field_review',self.field_payload(personnel_threat='reported_ongoing_danger'))
        self.assertTrue(self.read()['urgent'])
        with patch('conflict.AREA',c.AREA|{'record_version':2}):
            self.assertTrue(any('区域范围已变化' in line for line in self.read()['lines']))

    def test_invalid_question_unknown_record_and_cross_observation(self):
        self.ready()
        for question in ('close-now',None,[],True):
            with self.assertRaises(ApiError):self.read(question)
        with self.assertRaises(ApiError):self.read(public_id='O999999')
        other=self.call('create',{'description':'另一观测','source_type':'patrol','source_record_id':'EXPLAIN-OTHER','observed_at':None,'personnel_threat':'unknown'},public_id=None)[0]
        value=self.read('evidence',other['public_id'])
        self.assertEqual(len(value['citations']),1)
        self.assertEqual(value['citations'][0]['source'],'EXPLAIN-OTHER')
        self.assertNotIn('DEMO28',json.dumps(value))
        self.assertTrue(any('未知' in line for line in value['lines']))

    def test_feedback_void_and_closed_change_explained_without_writes(self):
        self.ready();self.attempt('delivered');self.submit();self.call('confirm_tracking_closure',self.cp('confirm'))
        n=self.detail()['notifications'][0]
        self.call('record_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'recipient_id':n['snapshot']['draft']['recipient']['id'],'received_at':'2026-11-03T10:00:00+08:00','reporter':'合成联络员',
            'method':'demo_worklog','source':'合成后补引用 <img>','content':'后补收到','actor':'登记人','checked':True})
        n=self.detail()['notifications'][0]
        self.call('void_feedback',{'expected_version':2,'notification_id':n['id'],'expected_notification_version':n['version'],
            'feedback_id':n['received_feedback'][0]['id'],'actor':'更正人','reason':'合成更正','checked':True})
        before=snapshot(self.db);value=self.read()
        self.assertTrue(any('结束后关联证据已变化' in line for line in value['lines']))
        self.assertTrue(any(r['kind']=='收到反馈（已作废）' and '<img>' in r['source'] for r in value['citations']))
        self.assertEqual(snapshot(self.db),before)

    def test_legacy_closure_snapshot_does_not_gain_false_change(self):
        self.ready();self.submit()
        with c.connect(self.db) as con:
            row=con.execute('SELECT id,basis_json FROM conflict_tracking_actions').fetchone()
            basis=json.loads(row['basis_json']);basis.pop('latest_danger_at')
            con.execute('UPDATE conflict_tracking_actions SET basis_json=? WHERE id=?',(json.dumps(basis,ensure_ascii=False),row['id']))
        self.assertEqual(self.closure()['state'],'pending')
        self.assertEqual(self.closure()['changed_fields'],[])
        self.call('confirm_tracking_closure',self.cp('confirm'))
        with c.connect(self.db) as con:
            row=con.execute('SELECT id,basis_json FROM conflict_tracking_actions ORDER BY id DESC LIMIT 1').fetchone()
            basis=json.loads(row['basis_json']);basis.pop('latest_danger_at')
            con.execute('UPDATE conflict_tracking_actions SET basis_json=? WHERE id=?',(json.dumps(basis,ensure_ascii=False),row['id']))
        self.assertFalse(self.closure()['evidence_changed_after_close'])


class DemoTests(unittest.TestCase):
    def test_new_isolated_packs_four_states_and_trace_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            first=conflict_demo.create_pack(Path(temp));db=Path(first['database']);before=db.read_bytes()
            second=conflict_demo.create_pack(Path(temp))
            self.assertNotEqual(first['database'],second['database']);self.assertEqual(db.read_bytes(),before)
            self.assertEqual([s['state_at_creation'] for s in first['scenarios']],['tracking','pending','closed','tracking'])
            self.assertTrue(first['synthetic']);self.assertFalse(first['model_connected'])
            trace=json.loads((db.parent/'trace.json').read_text(encoding='utf-8'))
            self.assertIn('reopen_tracking',[r['action'] for r in trace])
            for s in first['scenarios']:
                with c.connect(db) as con:
                    result=explain(con,s['public_id'],'closure')
                self.assertTrue(result['lines'])


class ExplanationHttpTests(test_conflict.HttpTests):
    def test_get_contract_and_post_rejected_no_receipts(self):
        prefix='/api/conflict/observations/'+self.id+'/explanations/'
        before=snapshot(self.db)
        status,body=self.http('GET',prefix+'progress');self.assertEqual(status,200)
        self.assertEqual(json.loads(body)['data']['public_id'],self.id)
        self.assertEqual(self.http('GET',prefix+'invalid')[0],422)
        self.assertEqual(self.http('GET',prefix+'progress?write=true')[0],422)
        self.assertEqual(self.http('POST',prefix+'progress','{}',{'Content-Type':'application/json','Idempotency-Key':'explain-post-key'})[0],404)
        self.assertEqual(self.http('GET','/api/conflict/observations/O999999/explanations/progress')[0],404)
        self.assertEqual(snapshot(self.db),before)


if __name__=='__main__':unittest.main()
