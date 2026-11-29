import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from server import make_server, connect


class StorageSliceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / 'events.sqlite3'
        self.start_server()

    def start_server(self):
        self.server = make_server(self.db, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def tearDown(self):
        self.stop_server()
        self.temp.cleanup()

    def request(self, method, path, payload=None, key='submission-test-001', extra_headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        headers = {'Content-Type': 'application/json', 'Idempotency-Key': key}
        headers.update(extra_headers or {})
        body = json.dumps(payload).encode('utf-8') if payload is not None else None
        con.request(method, path, body=body, headers=headers)
        result = con.getresponse()
        status = result.status
        data = json.loads(result.read())
        con.close()
        return status, data

    def save(self, payload=None, key='submission-test-001', **kwargs):
        return self.request('POST', '/api/v1/events', payload or {'description': '东门发现疑似受伤鸟类。'}, key, **kwargs)

    def counts(self):
        with connect(self.db) as con:
            return tuple(con.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ['events','reports','audit_entries'])

    def test_normal_save_preserves_report_and_unknowns(self):
        status, body = self.save()
        self.assertEqual(status, 201)
        record = body['data']
        self.assertEqual(record['status'], 'pending_verification')
        self.assertIsNone(record['observed_at'])
        self.assertIsNone(record['quantity'])
        self.assertEqual(record['personnel_risk'], 'unknown')
        status, detail = self.request('GET', '/api/v1/events/' + record['public_id'])
        self.assertEqual(detail['data']['reports'][0]['raw_text'], '东门发现疑似受伤鸟类。')
        self.assertEqual(self.counts(), (1, 1, 1))
        self.assertEqual(len(detail['data']['timeline']), 1)

    def test_same_submission_replayed_once(self):
        first = self.save()[1]
        status, second = self.save()
        self.assertEqual(status, 200)
        self.assertTrue(second['replayed'])
        self.assertEqual(first['data']['public_id'], second['data']['public_id'])
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_same_key_different_payload_conflicts(self):
        self.save()
        status, body = self.save({'description': '另一件不同的事件'})
        self.assertEqual(status, 409)
        self.assertEqual(body['error']['code'], 'IDEMPOTENCY_CONFLICT')
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_concurrent_same_submission_has_one_record(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.save(), range(2)))
        self.assertEqual(sorted(r[0] for r in results), [200, 201])
        self.assertEqual(self.counts(), (1, 1, 1))

    def test_invalid_inputs_never_persist(self):
        cases = [
          {'description':'   '}, {'description':'鸟'*2001},
          {'description':'鸟','quantity':0}, {'description':'鸟','quantity':1.5},
          {'description':'鸟','quantity':True}, {'description':'鸟','quantity':1000},
          {'description':'鸟','observed_at':'not-time'},
          {'description':'鸟','observed_at':'2999-01-01T00:00:00+08:00'},
          {'description':'鸟','personnel_risk':'safe'},
          {'description':'鸟','status':'closed'},
        ]
        for i, payload in enumerate(cases):
            with self.subTest(payload=payload):
                status, body = self.save(payload, key=f'invalid-case-{i:03d}')
                self.assertEqual(status, 422)
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_transaction_rolls_back_if_report_insert_fails(self):
        with connect(self.db) as con:
            con.execute("CREATE TRIGGER reject_report BEFORE INSERT ON reports BEGIN SELECT RAISE(ABORT,'test fault'); END")
        status, _ = self.save()
        self.assertEqual(status, 503)
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_restart_reads_database(self):
        record = self.save()[1]['data']
        self.stop_server()
        self.start_server()
        status, body = self.request('GET', '/api/v1/events/' + record['public_id'])
        self.assertEqual(status, 200)
        self.assertEqual(body['data']['description'], record['description'])

    def test_unknown_objects_and_unimplemented_writes(self):
        self.assertEqual(self.request('GET', '/api/v1/events/E999999')[0], 404)
        self.assertEqual(self.request('POST', '/api/v1/events/E000001/tasks', {'team':'B'})[0], 422)
        self.assertEqual(self.request('GET', '/server.py')[0], 404)
        self.assertEqual(self.request('GET', '/../server.py')[0], 404)
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_foreign_origin_cannot_write(self):
        status, body = self.save(extra_headers={'Origin':'https://example.org'})
        self.assertEqual(status, 403)
        self.assertEqual(self.counts(), (0, 0, 0))

    def test_submission_lookup_recovers_unknown_response(self):
        first = self.save()[1]['data']
        status, found = self.request('GET','/api/v1/submissions/submission-test-001')
        self.assertEqual(status, 200)
        self.assertEqual(first['public_id'], found['data']['public_id'])
        self.assertEqual(self.request('GET','/api/v1/submissions/unknown-test-key')[0], 404)

    def test_danger_is_recorded_without_inventing_dispatch(self):
        status, body = self.save({'description':'疑似有人受伤','personnel_risk':'possible_danger'})
        self.assertEqual(status, 201)
        self.assertEqual(body['data']['status'], 'pending_verification')
        self.assertEqual(body['data']['personnel_risk'], 'possible_danger')

    def test_script_text_remains_verbatim_data(self):
        text = '<img src=x onerror=alert(1)>疑似受伤鸟类'
        _, body = self.save({'description':text})
        detail = self.request('GET','/api/v1/events/'+body['data']['public_id'])[1]['data']
        self.assertEqual(detail['reports'][0]['raw_text'], text)

    def review_payload(self, version=1):
        return {'expected_version':version, 'facts':{'location_label':'演示东门巡护路', 'observed_at':None,
            'animal_description':'疑似鸟类，物种待专业核实', 'quantity':1, 'personnel_risk':'no_injury_reported'},
            'verified_fields':['location_label','personnel_risk'], 'source':'演示巡护员电话', 'reason':'核对地点及现场人员情况'}

    def review(self, payload=None, key='review-test-001'):
        return self.request('POST','/api/v1/events/E000001/reviews', self.review_payload() if payload is None else payload,key)

    def test_review_preserves_original_and_tracks_provenance_restart(self):
        self.save()
        status, saved = self.review()
        self.assertEqual(status,201)
        self.assertEqual(saved['data']['before']['location_label'],None)
        self.stop_server(); self.start_server()
        detail=self.request('GET','/api/v1/events/E000001')[1]['data']
        self.assertEqual(detail['record_version'],2)
        self.assertEqual(detail['current_facts']['location_label'],'演示东门巡护路')
        self.assertIsNone(detail['location_label'])
        self.assertEqual(detail['reports'][0]['raw_text'],'东门发现疑似受伤鸟类。')
        self.assertEqual(detail['reviews'][0]['source'],'演示巡护员电话')
        self.assertEqual(detail['timeline'][-1]['action'],'facts_reviewed')
        self.assertEqual(detail['status'],'pending_verification')

    def test_review_replay_after_new_version_returns_original_receipt(self):
        self.save();first=self.review()[1]['data']
        self.assertEqual(self.review(self.review_payload(2),'review-second-002')[0],201)
        status, replay=self.review()
        self.assertEqual(status,200);self.assertTrue(replay['replayed'])
        self.assertEqual(replay['data'],first)
        payload=self.review_payload();payload['reason']='不同说明'
        self.assertEqual(self.review(payload)[0],409)
        self.assertEqual(self.counts(),(1,1,3))

    def test_review_concurrent_versions_conflict_and_dedup(self):
        self.save()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda key:self.review(key=key), ['review-concurrent-1','review-concurrent-2']))
        self.assertEqual(sorted(r[0] for r in results),[201,409])
        winner=next(k for k,r in zip(['review-concurrent-1','review-concurrent-2'], results) if r[0]==201)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([r[0] for r in pool.map(lambda _:self.review(key=winner),range(2))],[200,200])
        self.assertEqual(self.counts(),(1,1,2))

    def test_invalid_review_and_missing_event_have_no_writes(self):
        self.save()
        mutations=[('source',''),('reason',''),('verified_fields',[]),('verified_fields',['quantity','quantity']),
            ('verified_fields',['status']),('verified_fields',['observed_at']),('expected_version',True),('facts',{'quantity':1})]
        for key,value in mutations:
            payload=self.review_payload();payload[key]=value
            self.assertEqual(self.review(payload)[0],422)
        payload=self.review_payload();payload['facts']['observed_at']='2999-01-01T00:00:00+08:00'
        self.assertEqual(self.review(payload)[0],422)
        self.assertEqual(self.request('POST','/api/v1/events/E999999/reviews',self.review_payload())[0],404)
        self.assertEqual(self.counts(),(1,1,1))

    def test_review_rollback_keeps_version_and_snapshots_atomic(self):
        self.save()
        with connect(self.db) as con:
            con.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON audit_entries BEGIN SELECT RAISE(ABORT,'fault'); END")
        self.assertEqual(self.review()[0],503)
        with connect(self.db) as con:
            self.assertEqual(con.execute('SELECT record_version FROM events').fetchone()[0],1)
            self.assertEqual(con.execute('SELECT count(*) FROM fact_reviews').fetchone()[0],0)
        self.assertEqual(self.counts(),(1,1,1))

    def test_resource_rules_and_no_dispatch_side_effects(self):
        self.save()
        path='/api/v1/events/E000001/resources?category=birds'
        blocked=self.request('GET',path)[1]['data']
        self.assertTrue(blocked['blockers']);self.assertFalse(any(r['eligible'] for r in blocked['items']))
        self.review()
        data=self.request('GET',path)[1]['data'];items={r['resource_id']:r for r in data['items']}
        self.assertTrue(items['DEMO-T01']['eligible'])
        self.assertTrue(items['DEMO-T05']['eligible'])
        self.assertTrue(items['DEMO-T06']['eligible'])
        for rid in ['DEMO-T02','DEMO-T03','DEMO-T04']:self.assertFalse(items[rid]['eligible'])
        self.assertIn('待确认',items['DEMO-I01']['reasons'][0])
        self.assertFalse(data['dispatched']);self.assertFalse(data['reserved'])
        self.assertEqual(self.counts(),(1,1,2))
        self.assertEqual(self.request('GET','/api/v1/events/E000001/resources?category=reptiles')[0],422)
        self.assertEqual(self.request('GET','/api/v1/events/E999999/resources?category=birds')[0],404)

    def test_danger_blocks_ordinary_resource_recommendation(self):
        self.save();payload=self.review_payload();payload['facts']['personnel_risk']='possible_danger';self.review(payload)
        data=self.request('GET','/api/v1/events/E000001/resources?category=birds')[1]['data']
        self.assertTrue(any('紧迫危险' in reason for reason in data['blockers']))
        self.assertFalse(any(r['eligible'] for r in data['items']))

    def test_review_foreign_origin_rejected(self):
        self.save()
        self.assertEqual(self.request('POST','/api/v1/events/E000001/reviews',self.review_payload(),extra_headers={'Origin':'https://example.org'})[0],403)
        self.assertEqual(self.counts(),(1,1,1))

    def test_additive_upgrade_backs_up_existing_database_and_preserves_seed_age(self):
        self.save();self.stop_server()
        with connect(self.db) as con:
            stamp=con.execute("SELECT observed_at FROM demo_resources WHERE resource_id='DEMO-T01'").fetchone()[0]
            con.execute('DROP TABLE fact_reviews')
        self.start_server()
        backups=list(self.db.parent.glob('events.before-step09-*.sqlite3'))
        self.assertEqual(len(backups),1)
        with connect(backups[0]) as con:self.assertEqual(con.execute('SELECT count(*) FROM events').fetchone()[0],1)
        with connect(self.db) as con:self.assertEqual(con.execute("SELECT observed_at FROM demo_resources WHERE resource_id='DEMO-T01'").fetchone()[0],stamp)
        self.assertEqual(self.request('GET','/api/v1/events/E000001')[0],200)


if __name__ == '__main__':
    unittest.main(verbosity=2)
