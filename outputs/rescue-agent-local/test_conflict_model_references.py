import unittest
from unittest.mock import patch
import conflict_tools as tools
import test_conflict_tools as fixtures
try:
    from conflict_model_references import ReferenceStore
except ModuleNotFoundError:
    ReferenceStore = None
from storage import ApiError


class ReferenceTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ConflictToolTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ConflictToolTests.tearDownClass.__func__)
    setUp = fixtures.ConflictToolTests.setUp
    scope = fixtures.ConflictToolTests.scope

    def store(self, **kwargs):
        self.assertIsNotNone(ReferenceStore, 'Local snapshot reference boundary missing')
        return ReferenceStore(**kwargs)

    def test_tool_order_and_every_local_record_roundtrip(self):
        store=self.store()
        scope=self.scope()
        before=self.db.read_bytes()
        refs=store.create(scope,[{'id':'T1','name':'get_conflict_closure_readiness'},
                                 {'id':'T2','name':'get_conflict_progress'}])
        view=store.read(scope.object_id,refs['token'],'T1')
        self.assertEqual(view['data']['question'],'closure')
        self.assertEqual(view['origin_request_id'],scope.request_id)
        self.assertEqual(view['object_id'],scope.object_id)
        self.assertEqual(view['data']['object_alias'],'synthetic-observation')
        original=tools.project(tools.validate_current(scope))['evidence_records']
        for index,row in enumerate(original,1):
            data=store.read(scope.object_id,refs['token'],'R'+str(index))
            self.assertEqual(data['data']['record']['record_id'],row['record_id'])
            self.assertTrue(data['data']['read_only'])
        self.assertEqual(before,self.db.read_bytes())

    def test_unknown_and_cross_object_references_rejected(self):
        store=self.store();scope=self.scope();refs=store.create(scope,[])
        for obj,token,alias in [('O999999',refs['token'],'R1'),
                                 (scope.object_id,'a'*32,'R1'),
                                 (scope.object_id,refs['token'],'R9999'),
                                 (scope.object_id,refs['token'],'T1')]:
            with self.assertRaises(ApiError):store.read(obj,token,alias)

    def test_ttl_capacity_and_original_scope_staleness(self):
        tick=[0];store=self.store(clock=lambda:tick[0],ttl=10,capacity=1)
        scope=self.scope();first=store.create(scope,[]);second=store.create(scope,[])
        with self.assertRaises(ApiError):store.read(scope.object_id,first['token'],'R1')
        tick[0]=10
        with self.assertRaises(ApiError):store.read(scope.object_id,second['token'],'R1')
        tick[0]=11;refs=store.create(scope,[])
        with patch.dict('conflict.AREA',{'record_version':999}):
            with self.assertRaises(ApiError):store.read(scope.object_id,refs['token'],'R1')

    def test_original_deadline_cannot_be_rebound(self):
        store=self.store();scope=self.scope();refs=store.create(scope,[])
        with patch('conflict.now',return_value='2099-01-01T00:00:00+00:00'):
            with self.assertRaises(ApiError) as caught:
                store.read(scope.object_id,refs['token'],'R1')
        self.assertEqual(caught.exception.code,'DEADLINE_EXPIRED')

    def test_caller_mutation_and_bad_tool_binding_do_not_change_snapshot(self):
        store=self.store();scope=self.scope()
        refs=store.create(scope,[{'id':'T1','name':'get_conflict_progress'}])
        refs['records'].clear();refs['tools'][0]['name']='FAKE'
        view=store.read(scope.object_id,refs['token'],'T1')
        view['data']['data'].clear()
        self.assertTrue(store.read(scope.object_id,refs['token'],'T1')['data']['data'])
        with self.assertRaises(ApiError):store.create(scope,[{'id':'T1','name':'write_tool'}])
