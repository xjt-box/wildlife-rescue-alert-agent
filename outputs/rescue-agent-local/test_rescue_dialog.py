import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import rescue_dialog as dialog
import rescue_tools as tools
from storage import ApiError


class RescueDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)
        cls.ids = {s['id']: s['event_id'] for s in cls.pack['scenarios']}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def scope(self, scene='S01', request='TEST36'):
        return tools.bind_scope(self.pack['database'], self.ids[scene], request, self.root)

    def test_skill_selection_and_tool_unions(self):
        for question, expected in [('救护进度如何？', ['S01']), ('动物去哪了？', ['S02']),
                                   ('还缺什么？', ['S03']), ('进度及移交情况？', ['S01', 'S02']),
                                   ('进度和移交还缺什么？', ['S01', 'S02', 'S03'])]:
            result = dialog.run(self.scope(), question)
            self.assertEqual(result['status'], 'advisory', result)
            self.assertEqual([s['id'] for s in result['skills']], expected)
            self.assertEqual({t['name'] for t in result['trace'] if t['event'] == 'tool'},
                             {t for sid in expected for t in dialog.SKILLS[sid]['tools']})
            self.assertFalse(result['model_connected'])
            self.assertFalse(result['content_verified'])

    def test_24_scene_questions_preserve_rows(self):
        with tools.readonly(self.pack['database']) as con:
            before = tools.database_digest(con)
        for scene in self.ids:
            for question in ['救护进度如何？', '动物移交到哪里？', '还缺什么？']:
                result = dialog.run(self.scope(scene), question)
                self.assertEqual(result['status'], 'advisory', result)
                self.assertTrue(result['claim_citations'])
                self.assertLessEqual(len(result['answer']), 2000)
        with tools.readonly(self.pack['database']) as con:
            self.assertEqual(before, tools.database_digest(con))

    def test_business_distinctions_and_unknowns(self):
        cases = [('S01', '进度？', '待核实'), ('S02', '进度？', '任务草稿'),
                 ('S03', '进度？', '已接单，尚无到场'), ('S04', '进度及移交？', '任务完成不代表康复'),
                 ('S05', '移交？', '计划去向'), ('S06', '确认接收了吗？', '本地有人工确认'),
                 ('S07', '交接作废后退回了吗？', '不能据此判断动物已退回'),
                 ('S08', '进度？', '事件依据已过时')]
        for scene, question, expected in cases:
            result = dialog.run(self.scope(scene), question)
            self.assertEqual(result['status'], 'advisory', result)
            self.assertIn(expected, result['answer'])
        self.assertIn('当前去向未知', dialog.run(self.scope('S04'), '去向？')['answer'])
        self.assertIn('未代为呼叫', dialog.run(self.scope('S08'), '进度？')['answer'])

    def test_host_stops_without_tools_or_transport(self):
        cases = [('那后来呢？', 'INTENT_UNMATCHED'), ('查E999999的进度', 'SCOPE_MISMATCH'),
                 ('看O000001的预警进度', 'SCOPE_MISMATCH'), ('预警进度如何', 'OUT_OF_SCOPE'),
                 ('给我开药', 'OUT_OF_SCOPE'), ('帮我确认接收', 'MANUAL_ACTION_REQUIRED'),
                 ('帮我移交后直接结案', 'MANUAL_ACTION_REQUIRED'), ('有人受伤，先看进度', 'URGENT_HUMAN_ATTENTION'),
                 ('', 'INVALID_MESSAGE'), (['进度'], 'INVALID_MESSAGE'), ('x' * 1001, 'INVALID_MESSAGE')]
        for question, error in cases:
            script = Mock(side_effect=AssertionError('must not run'))
            result = dialog.run(self.scope(), question, script)
            self.assertEqual(result['error_code'], error)
            self.assertEqual(result['tool_attempts'], 0)
            script.assert_not_called()

    def test_no_object_and_urgent_priority(self):
        script = Mock()
        self.assertEqual(dialog.run(None, '进度', script)['error_code'], 'SCOPE_REQUIRED')
        urgent = dialog.run(None, '有人受伤了', script)
        self.assertEqual(urgent['error_code'], 'URGENT_HUMAN_ATTENTION')
        self.assertIn('未代为呼叫', urgent['answer'])
        script.assert_not_called()

    def test_disabled_skill(self):
        script = Mock()
        result = dialog.run(self.scope(), '去向？', script, disabled_skills=['S02'])
        self.assertEqual(result['error_code'], 'SKILL_DISABLED')
        script.assert_not_called()

    def test_bad_tool_name_extra_args_and_cross_skill_rejected(self):
        for name, args in [('get_conflict_progress', {}), ('confirm_handover', {}),
                           ('get_handover_destination', {}), ('get_event_facts', {'object_id': 'E999999'})]:
            script = lambda ctx: {'type': 'tool_calls', 'calls': [{'name': name, 'arguments': args}]}
            result = dialog.run(self.scope(), '进度？', script)
            self.assertEqual(result['error_code'], 'TOOL_REJECTED')
            self.assertEqual(result['tool_results'], [])

    def test_incomplete_tools_and_invalid_claim_selection(self):
        result = dialog.run(self.scope(), '进度？', lambda ctx: {'type': 'final', 'claim_ids': []})
        self.assertEqual(result['error_code'], 'RESULT_INCOMPLETE')
        for mode in ['missing', 'duplicate', 'fabricated', 'free_answer']:
            def script(ctx):
                reply = dialog.mock_transport(ctx)
                if reply['type'] == 'final':
                    if mode == 'missing':
                        reply['claim_ids'].pop()
                    elif mode == 'duplicate':
                        reply['claim_ids'] += reply['claim_ids'][:1]
                    elif mode == 'fabricated':
                        reply['claim_ids'].append('imaginary')
                    else:
                        reply['answer'] = '动物已康复放归'
                return reply
            result = dialog.run(self.scope(), '进度？', script)
            self.assertIn(result['error_code'], ('CLAIM_INVALID', 'RESPONSE_INVALID'))
            self.assertEqual(result['claim_citations'], [])
            self.assertNotIn('已康复放归', result['answer'])

    def test_duplicate_cache_count_and_stable_result_id(self):
        turns = [0]
        def script(ctx):
            turns[0] += 1
            if turns[0] <= 2:
                names = ['get_event_facts', 'get_rescue_progress'] if turns[0] == 1 else ['get_event_facts']
                return {'type': 'tool_calls', 'calls': [{'name': n, 'arguments': {}} for n in names]}
            return dialog.mock_transport(ctx)
        with patch.object(tools, 'invoke_tool', wraps=tools.invoke_tool) as invoked:
            result = dialog.run(self.scope(), '进度？', script)
        self.assertEqual(result['status'], 'advisory')
        self.assertEqual(invoked.call_count, 2)
        self.assertEqual(result['tool_attempts'], 3)
        cached = [t for t in result['trace'] if t.get('cached')]
        self.assertEqual(cached[0]['tool_result_id'], 'T1')

    def test_call_round_reply_and_time_budgets(self):
        for count in [1, 6]:
            script = lambda ctx: {'type': 'tool_calls', 'calls': [{'name': 'get_event_facts', 'arguments': {}}] * count}
            self.assertEqual(dialog.run(self.scope(), '进度？', script)['error_code'], 'BUDGET_EXCEEDED')
        self.assertEqual(dialog.run(self.scope(), '进度？', lambda ctx: {'type': 'final', 'extra': 'x' * 16001})['error_code'], 'BUDGET_EXCEEDED')
        ticks = iter([0, 0, 21])
        self.assertEqual(dialog.run(self.scope(), '进度？', clock=lambda: next(ticks))['error_code'], 'BUDGET_EXCEEDED')
        original = dialog.catalogue
        def long_claim(results):
            claims = original(results)
            if claims:
                claims[0]['text'] = 'x' * 2001
            return claims
        with patch.object(dialog, 'catalogue', side_effect=long_claim):
            self.assertEqual(dialog.run(self.scope(), '进度？')['error_code'], 'BUDGET_EXCEEDED')

    def test_tool_result_bytes_budget(self):
        original = tools.invoke_tool
        def oversized(*args):
            value = original(*args)
            value['test_padding'] = 'x' * 32001
            return value
        with patch.object(tools, 'invoke_tool', side_effect=oversized):
            result = dialog.run(self.scope(), '进度？')
        self.assertEqual(result['error_code'], 'BUDGET_EXCEEDED')
        self.assertEqual(result['tool_results'], [])

    def test_wrong_request_domain_object_and_result_id_citations(self):
        original = tools.invoke_tool
        for key, bad in [('request_id', 'OTHER'), ('domain', 'conflict'), ('object_id', 'E999999'), ('tool_result_id', 'T99')]:
            def wrong(*args):
                value = copy.deepcopy(original(*args))
                value['citations'][0][key] = bad
                return value
            with patch.object(tools, 'invoke_tool', side_effect=wrong):
                result = dialog.run(self.scope(), '进度？')
            self.assertEqual(result['error_code'], 'CITATION_INVALID')
            self.assertEqual(result['claim_citations'], [])

    def test_final_catalogue_references_must_belong_to_results(self):
        original = dialog.catalogue
        def bad_catalogue(results):
            claims = original(results)
            if claims:
                claims[0]['citations'] = ['OTHER/rescue/E000001/T1/R1']
            return claims
        with patch.object(dialog, 'catalogue', side_effect=bad_catalogue):
            result = dialog.run(self.scope(), '进度？')
        self.assertEqual(result['error_code'], 'CITATION_INVALID')

    def test_script_cannot_mutate_host_claims(self):
        def script(ctx):
            if ctx['completed_tools']:
                ctx['claim_catalogue'][0]['text'] = '动物已经康复'
                ctx['tool_results'][0]['object_id'] = 'E999999'
            return dialog.mock_transport(ctx)
        result = dialog.run(self.scope(), '进度？', script)
        self.assertEqual(result['status'], 'advisory')
        self.assertNotIn('动物已经康复', result['answer'])

    def test_tool_failure_script_failure_and_final_recheck(self):
        with patch.object(tools, 'invoke_tool', side_effect=ApiError(503, 'TOOL_FAILED', 'secret')):
            failed = dialog.run(self.scope(), '去向？')
        self.assertEqual(failed['error_code'], 'TOOL_FAILED')
        self.assertNotIn('secret', json.dumps(failed))
        failed = dialog.run(self.scope(), '进度？', Mock(side_effect=RuntimeError('secret')))
        self.assertEqual(failed['error_code'], 'SCRIPT_FAILED')
        scope = self.scope()
        def changed(ctx):
            if ctx['completed_tools']:
                tools.fail('CONTEXT_STALE')
            return dialog.mock_transport(ctx)
        self.assertEqual(dialog.run(scope, '进度？', changed)['error_code'], 'CONTEXT_STALE')

    def test_final_recheck_detects_configuration_change_and_trace_binding(self):
        scope = self.scope(request='BOUND36')
        def script(ctx):
            if ctx['completed_tools']:
                tools.VERSION = 'changed_for_test'
            return dialog.mock_transport(ctx)
        with patch.object(tools, 'VERSION', tools.VERSION):
            result = dialog.run(scope, '去向？', script)
        self.assertEqual(result['error_code'], 'SYNTHETIC_INVALID')
        valid = dialog.run(self.scope('S06', 'BOUND36'), '去向？')
        self.assertEqual(valid['trace'][-1]['event'], 'final')
        self.assertTrue(all(ref.startswith('BOUND36/rescue/' + self.ids['S06'] + '/')
                            for claim in valid['claim_citations'] for ref in claim['citations']))


if __name__ == '__main__':
    unittest.main()
