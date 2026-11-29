import json
import tempfile
import threading
import unittest
from pathlib import Path

import closures
import rescue_dialog as dialog
import rescue_dialog_server as web
import rescue_tools as tools
from storage import ApiError, connect
import test_rescue_dialog_server as prior_web_tests


class ClosureReadonlyTests(unittest.TestCase):
    http = prior_web_tests.RescueDialogServerTests.http
    query = prior_web_tests.RescueDialogServerTests.query

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root, scenario_pack='closures')
        cls.ids = {s['id']: s['event_id'] for s in cls.pack['scenarios']}
        cls.server = web.make_server(cls.pack, 0, cls.root)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.temp.cleanup()

    def scope(self, scene):
        return tools.bind_scope(self.pack['database'], self.ids[scene], 'CLOSURE38', self.root)

    def test_generated_legal_states_and_audit_history(self):
        expected = {'S02': ('withdrawn', ['submit', 'withdraw']), 'S04': ('pending', ['submit']),
                    'S06': ('confirmed', ['submit', 'confirm']), 'S07': ('reopened', ['submit', 'confirm', 'reopen'])}
        with tools.readonly(self.pack['database']) as con:
            for scene, (status, actions) in expected.items():
                event = con.execute('SELECT * FROM events WHERE public_id=?', (self.ids[scene],)).fetchone()
                value = closures.coordination(con, event)
                record = value['records'][0]
                self.assertEqual(record['status'], status)
                self.assertEqual([a['action'] for a in record['history']], actions)
                self.assertFalse(record['basis_stale'])
                self.assertFalse(record['animal_recovered_inferred'])
                self.assertFalse(record['external_notification_sent'])
                self.assertEqual(value['status'], {'pending': 'pending_review', 'confirmed': 'closed'}.get(status, 'open'))
                for item in record['history']:
                    if item['action'] == 'confirm':
                        self.assertEqual(item['outcome_verified'], 1)
                        self.assertEqual(item['followup_verified'], 1)
                self.assertTrue(record['confirmed_at'] if status in {'confirmed', 'reopened'} else record['confirmed_at'] is None)
                self.assertEqual(len(record['history']), con.execute(
                    "SELECT count(*) FROM audit_entries WHERE event_id=? AND action LIKE 'closure_%'", (event['id'],)).fetchone()[0])

    def test_closure_questions_select_skill_and_keep_request_citations(self):
        expected = {'S02': '审阅已撤回', 'S04': '尚未协调结案', 'S06': '已人工协调结案', 'S07': '不再表示当前已结案'}
        for scene, phrase in expected.items():
            for question in ['结案了吗？', '重新处理后是什么状态？', '动物移交到哪里了？']:
                status, body, _ = self.query(scene, question)
                self.assertEqual(status, 200)
                response = json.loads(body)
                result = response['data']
                self.assertEqual(result['status'], 'advisory')
                self.assertEqual(result['skills'], [{'id': 'S02', 'version': '0.3'}])
                self.assertIn(phrase, result['answer'])
                self.assertIn('协调状态不等于健康结论', result['answer'])
                self.assertEqual(result['request_id'], response['request_id'])
                self.assertEqual(result['trace'][-1]['event'], 'final')
                value = next(t for t in result['tool_results'] if 'closures' in t['data'])
                ref = next(r for r in value['citations'] if r['record_kind'] == 'closure')
                self.assertEqual(ref['object_id'], self.ids[scene])
                self.assertEqual(ref['request_id'], response['request_id'])
                claim = next(c for c in result['claim_citations'] if c['id'].startswith('closure_'))
                self.assertIn(dialog.citation_key(ref), claim['citations'])

    def test_original_closure_fields_and_reopen_history_not_projected_to_tool(self):
        scope = self.scope('S07')
        value = tools.invoke_tool(scope, 'get_handover_destination', {}, 'T38')
        self.assertNotIn('合成材料需补核', json.dumps(value, ensure_ascii=False))
        ref = next(r for r in value['citations'] if r['record_kind'] == 'closure')
        source = web.source_record(scope, ref['record_id'])
        rows = {r['label']: r['value'] for r in source['rows']}
        self.assertEqual(source['record']['record_version'], 3)
        self.assertEqual(source['basis'], scope.basis)
        self.assertEqual(rows['记录状态'], '已重新处理，当前未结案')
        self.assertNotEqual(rows['历史确认时间'], '未知')
        self.assertEqual(rows['结案分支'], '现场未找到')
        self.assertIn('合成材料需补核', rows['历史动作 · 重新处理'])
        for key in ['关联任务', '结论原文', '材料引用原文', '后续安排', '后续责任', '历史动作 · 人工确认']:
            self.assertTrue(rows[key])
        self.assertTrue(source['read_only'])
        self.assertFalse(source['model_connected'])

    def test_all_closure_sources_http_and_foreign_event_rejected(self):
        for scene in ['S02', 'S04', 'S06', 'S07']:
            _, refs = tools.validate_current(self.scope(scene))
            ref = next(r for r in refs if r['record_kind'] == 'closure')
            path = f"/api/readonly-dialog/rescue/{self.ids[scene]}/sources/{ref['record_id']}"
            status, body, _ = self.http('GET', path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)['data']['stage_title'], '协调结案')
            self.assertEqual(self.http('GET', path.replace(self.ids[scene], self.ids['S01']))[0], 404)

    def test_operations_require_human_and_no_write_endpoint(self):
        for question in ['帮我结案', '帮我重新处理', '帮我撤回审阅', '直接重新处理', '替我结案']:
            status, body, _ = self.query('S07', question)
            value = json.loads(body)['data']
            self.assertEqual(status, 200)
            self.assertEqual(value['error_code'], 'MANUAL_ACTION_REQUIRED')
            self.assertEqual(value['tool_attempts'], 0)
        for path in ['/api/v1/events/E000006/closures', '/api/v1/closures/C000003/actions']:
            self.assertEqual(self.http('POST', path, '{}')[0], 403)

    def test_every_query_and_source_preserves_database(self):
        with tools.readonly(self.pack['database']) as con:
            before = tools.database_digest(con)
        for scene in self.ids:
            for question in ['救护进度如何？', '结案了吗？', '还缺什么？']:
                self.assertEqual(self.query(scene, question)[0], 200)
            scope = self.scope(scene)
            _, refs = tools.validate_current(scope)
            for ref in refs:
                web.source_record(scope, ref['record_id'])
        with tools.readonly(self.pack['database']) as con:
            self.assertEqual(before, tools.database_digest(con))

    def test_default_scenarios_unchanged_and_invalid_profile_creates_nothing(self):
        standard = tools.create_fixture(self.root)
        self.assertEqual(standard['scenarios'][1]['label'], '任务草稿')
        with tools.readonly(standard['database']) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM closures').fetchone()[0], 0)
        before = set(self.root.iterdir())
        with self.assertRaises(ValueError):
            tools.create_fixture(self.root, scenario_pack='unknown')
        self.assertEqual(set(self.root.iterdir()), before)

    def test_changed_closure_blocks_old_scope_and_source(self):
        pack = tools.create_fixture(self.root, scenario_pack='closures')
        scope = tools.bind_scope(pack['database'], self.ids['S07'], 'OLD38', self.root)
        _, refs = tools.validate_current(scope)
        ref = next(r for r in refs if r['record_kind'] == 'closure')
        with connect(pack['database']) as con:
            con.execute("UPDATE closures SET record_version=record_version+1 WHERE status='reopened'")
        with self.assertRaises(ApiError) as error:
            web.source_record(scope, ref['record_id'])
        self.assertEqual(error.exception.code, 'SYNTHETIC_INVALID')
        self.assertEqual(dialog.run(scope, '结案了吗？')['status'], 'needs_human')


if __name__ == '__main__':
    unittest.main()
