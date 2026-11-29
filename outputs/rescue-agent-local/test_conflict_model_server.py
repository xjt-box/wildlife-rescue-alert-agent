import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import conflict_tools as tools
from test_model_adapter import wire, call
try:
    import conflict_model_server as web
except ModuleNotFoundError:
    web = None


class ConflictModelServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if web is None:
            return
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)

    @classmethod
    def tearDownClass(cls):
        if web is not None:
            cls.temp.cleanup()

    def setUp(self):
        self.assertIsNotNone(web, 'Dedicated conflict model HTTP boundary is missing')
        self.server = web.make_server(self.pack, 0, self.root)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.id = self.pack['scenarios'][0]['public_id']
        self.before = Path(self.pack['database']).read_bytes()

    def tearDown(self):
        if hasattr(self, 'server'):
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
            self.assertEqual(self.before, Path(self.pack['database']).read_bytes())

    def http(self, method, path, payload=None, headers=None):
        con = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            con.request(method, path, payload, headers or {})
            response = con.getresponse()
            return response.status, response.read()
        finally:
            con.close()

    def query(self, question='progress', object_id=None, extra=None):
        body = {'question': question, 'client_request_id': 'WEB_TEST'}
        body.update(extra or {})
        return self.http('POST', '/api/conflict-model/'+(object_id or self.id)+'/query',
                         json.dumps(body), {'Content-Type':'application/json'})

    def test_mock_all_four_objects_three_questions_and_binding(self):
        for scene in self.pack['scenarios']:
            for question in ('progress', 'closure', 'evidence'):
                status, raw = self.query(question, scene['public_id'])
                self.assertEqual(status, 200, raw)
                body = json.loads(raw)
                self.assertEqual(body['object_id'], scene['public_id'])
                self.assertEqual(body['question'], question)
                self.assertEqual(body['client_request_id'], 'WEB_TEST')
                self.assertEqual(body['request_id'], body['data']['trace']['request_id'])
                self.assertEqual(body['data']['status'], 'advisory', raw)
                self.assertFalse(body['data']['model_connected'])

    def test_unknown_object_extra_keys_free_text_and_writes_never_send(self):
        sent = []
        self.server.send_model = lambda *a: sent.append(a)
        for question, oid, extra in [('progress','O999999',{}), ('随便问',self.id,{}),
                                     ('progress',self.id,{'path':'SECRET'})]:
            self.assertIn(self.query(question, oid, extra)[0], (403,422))
        self.assertEqual(self.http('POST','/api/conflict/observations','{}')[0], 403)
        self.assertEqual(self.http('GET','/api/conflict-model/'+self.id+'/query')[0], 404)
        self.assertEqual(self.http('GET','/api/conflict-model/health?secret=1')[0],422)
        self.assertEqual(sent, [])

    def test_failure_redacted_no_retry_and_usage_preserved(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            return wire({'role':'assistant','content':'SECRET invalid'}, usage={'total_tokens':7})
        self.server.send_model = send
        status, raw = self.query()
        self.assertEqual(status, 200)
        result = json.loads(raw)['data']
        self.assertEqual(result['status'],'human_review')
        self.assertEqual(result['stop'],'MODEL_ANSWER_JSON')
        self.assertNotIn('answer',result)
        self.assertNotIn(b'SECRET',raw)
        self.assertEqual(len(sent),1)
        self.assertEqual(result['trace']['api_calls'][0]['json_failure'],'syntax')
        self.assertEqual(result['trace']['api_calls'][0]['usage']['total_tokens'],7)

    def test_session_budget_and_busy_reject_before_send(self):
        self.server.model_attempts = 72
        self.assertEqual(self.query()[0],429)
        self.server.model_attempts = 0
        self.server.query_lock.acquire()
        try:
            self.assertEqual(self.query()[0],409)
        finally:
            self.server.query_lock.release()

    def test_per_request_three_attempt_limit(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            return wire({'role':'assistant','content':'bad'})
        self.server.send_model = send
        def excessive(scope, question, transport, **kwargs):
            for _ in range(4):
                transport({},1)
        with patch.object(web.adapter,'run',side_effect=excessive):
            status, raw = self.query()
        self.assertEqual(status,429)
        self.assertEqual(len(sent),3)
        self.assertEqual(self.server.model_attempts,3)

    def test_assets_health_readonly_projection_and_sources(self):
        for path in ('/','/conflict-model.js','/conflict-model.css'):
            self.assertEqual(self.http('GET',path)[0],200)
        health = json.loads(self.http('GET','/api/conflict-model/health')[1])
        self.assertEqual(health['model_mode'],'mock_chat_completions')
        self.assertFalse(health['model_usage_billed'])
        self.assertFalse(health['model_pricing_known'])
        body = json.loads(self.http('GET','/api/conflict-model/observations')[1])
        self.assertEqual(len(body['data']),4)
        data = json.loads(self.http('GET','/api/conflict-model/'+self.id+'/basis')[1])['data']
        self.assertTrue(data['synthetic_external_projection'])
        self.assertNotIn('point_m',json.dumps(data))
        self.assertEqual(self.http('POST','/api/conflict-model/'+self.id+'/query','{}',
                                   {'Content-Type':'application/json','Origin':'https://example.com'})[0],403)

    def test_default_ignores_remote_environment_and_invalid_pack_rejected(self):
        with patch.object(web,'configured_transport',side_effect=AssertionError('network config accessed')):
            other = web.make_server(self.pack,0,self.root)
            other.server_close()
        bad = dict(self.pack, database=str(self.root/'missing.sqlite3'))
        with self.assertRaises(Exception):
            web.make_server(bad,0,self.root)

    def test_explicit_remote_uses_configured_transport_without_startup_call(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            return web.mock_send(payload, timeout)
        with patch.object(web,'configured_transport',return_value=(send,'SECRET_MODEL',True,'remote_chat_completions')):
            remote = web.make_server(self.pack,0,self.root,remote=True)
        self.assertEqual(sent,[])
        remote.server_close()
        self.server.shutdown();self.server.server_close();self.thread.join()
        self.server=remote=web.make_server(self.pack,0,self.root)
        self.server.send_model=send
        self.server.remote=True
        self.server.model_name='SECRET_MODEL'
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        health=json.loads(self.http('GET','/api/conflict-model/health')[1])
        self.assertTrue(health['model_usage_billed'])
        self.assertFalse(health['model_connected'])
        status,raw=self.query()
        self.assertEqual(status,200)
        self.assertTrue(json.loads(raw)['data']['model_connected'])
        self.assertNotIn(b'SECRET_MODEL',raw)
        self.assertEqual(len(sent),2)
        with patch.object(web,'configured_transport',return_value=(send,'SECRET_MODEL',False,'mock_chat_completions')):
            with self.assertRaises(Exception):
                web.make_server(self.pack,0,self.root,remote=True)

    def test_duplicate_body_unknown_source_and_source_read_only(self):
        path='/api/conflict-model/'+self.id+'/query'
        for body in ('{"question":"progress","question":"closure","client_request_id":"X"}',
                     '{bad',json.dumps({'question':[],'client_request_id':'X'})):
            self.assertEqual(self.http('POST',path,body,{'Content-Type':'application/json'})[0],422)
        self.assertEqual(self.http('POST',path,'{}',{'Content-Type':'text/plain'})[0],415)
        self.assertEqual(self.http('GET','/api/conflict-model/'+self.id+'/sources/field_review:999999')[0],404)
        scope=tools.bind_scope(self.pack['database'],self.id,'TEST',self.root)
        record=tools.project(tools.validate_current(scope))['evidence_records'][0]
        status,raw=self.http('GET','/api/conflict-model/'+self.id+'/sources/'+record['record_id'])
        self.assertEqual(status,404, 'Unbound raw record route must not bypass snapshot validation')

    def test_query_and_basis_reference_snapshots_are_local_and_bound(self):
        sent=[]
        def send(payload,timeout):
            sent.append(payload)
            if len(sent)==1:
                return wire({'role':'assistant','tool_calls':[
                    call('get_conflict_progress','A'),call('get_conflict_closure_readiness','B')]},'tool_calls')
            return wire({'role':'assistant','content':json.dumps({'answer':'跟踪未结束，缺现场复核。人员安全需核对。','citations':['T1','T2']})})
        self.server.send_model=send
        status,raw=self.query();self.assertEqual(status,200)
        body=json.loads(raw)
        self.assertIn('references',body,'Successful answer needs a bound local reference snapshot')
        refs=body['references'];token=refs['token']
        prefix='/api/conflict-model/'+self.id+'/references/'+token+'/'
        status,raw=self.http('GET',prefix+'T1');self.assertEqual(status,200,raw)
        view=json.loads(raw)['data'];self.assertEqual(view['data']['question'],'progress')
        self.assertEqual(view['origin_request_id'],body['request_id'])
        self.assertEqual(self.http('GET',prefix+'R1')[0],200)
        foreign=self.pack['scenarios'][1]['public_id']
        self.assertEqual(self.http('GET',prefix.replace(self.id,foreign)+'R1')[0],403)
        self.assertEqual(self.http('GET',prefix+'R99999')[0],404)
        basis=json.loads(self.http('GET','/api/conflict-model/'+self.id+'/basis')[1])
        self.assertIn('references',basis)
        self.assertEqual(len(sent),2)
        self.assertNotIn(token,json.dumps(sent))
        self.assertNotIn('source_record_id',json.dumps(sent))
        for payload in sent:
            self.assertNotIn('record_id',json.dumps(payload))
