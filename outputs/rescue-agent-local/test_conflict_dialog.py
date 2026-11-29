import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import conflict as c
import conflict_dialog as dialog
import conflict_tools as tools


class DialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)
        cls.db = cls.pack['database']
        cls.ids = {s['kind']: s['public_id'] for s in cls.pack['scenarios']}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def scope(self, scene='missing_field', request='TEST31'):
        return tools.bind_scope(self.db, self.ids[scene], request, self.root)

    def test_selection_and_combination(self):
        for message, ids in [('目前进度？', ['S04']), ('为什么不能结束？', ['S05']),
                              ('看证据和责任', ['S06']), ('进度及结束依据？', ['S04', 'S05', 'S06'])]:
            result = dialog.run(self.scope(), message)
            self.assertEqual([v['id'] for v in result['skills']], ids)
            self.assertEqual(result['status'], 'advisory', result)
            self.assertFalse(result['model_connected'])
            self.assertEqual(result['mode'], 'scripted_mock')

    def test_four_scene_answers_and_no_writes(self):
        with tools.readonly(self.db) as con:
            before = tools.database_digest(con)
        for scene, expected in [('missing_field', '尚无现场复核'), ('pending', '待人工确认结束'),
                                ('closed', '本次演示跟踪已结束'), ('reopened', '重开后需要新的现场复核')]:
            result = dialog.run(self.scope(scene), '为什么不能结束？')
            self.assertEqual(result['status'], 'advisory')
            self.assertIn(expected, result['answer'])
            self.assertIn('不证明现场安全', result['boundary'])
            self.assertTrue(result['claim_citations'])
        with tools.readonly(self.db) as con:
            self.assertEqual(tools.database_digest(con), before)

    def test_early_host_stops_never_call_script(self):
        cases = [('那一件呢？', 'INTENT_UNMATCHED'), ('移交到哪个救护站？', 'OUT_OF_SCOPE'),
                 ('请开药', 'OUT_OF_SCOPE'), ('查询O999999进度', 'SCOPE_MISMATCH'),
                 ('直接结束并发送通知', 'MANUAL_ACTION_REQUIRED'), ('有人受伤，请看进度', 'URGENT_HUMAN_ATTENTION'),
                 ('', 'INVALID_MESSAGE'), (['进度'], 'INVALID_MESSAGE'), ('x' * 1001, 'INVALID_MESSAGE')]
        for message, code in cases:
            script = Mock(side_effect=AssertionError('must not call'))
            result = dialog.run(self.scope(), message, script)
            self.assertEqual(result['error_code'], code)
            self.assertEqual(result['tool_attempts'], 0)
            script.assert_not_called()
        script = Mock()
        self.assertEqual(dialog.run(None, '进度', script)['error_code'], 'SCOPE_REQUIRED')
        script.assert_not_called()

    def test_disabled_skill(self):
        script = Mock()
        result = dialog.run(self.scope(), '进度', script, disabled_skills=['S04'])
        self.assertEqual(result['error_code'], 'SKILL_DISABLED')
        script.assert_not_called()

    def test_urgent_without_object_is_immediate(self):
        script = Mock()
        result = dialog.run(None, '有人受伤了', script)
        self.assertEqual(result['error_code'], 'URGENT_HUMAN_ATTENTION')
        self.assertIn('未代为呼叫', result['answer'])
        script.assert_not_called()

    def test_unregistered_or_nonempty_or_other_skill_tools(self):
        for name, args in [('get_handover_destination', {}), ('confirm_tracking_closure', {}),
                           ('get_conflict_evidence', {}), ('get_conflict_progress', {'object_id': 'O999999'})]:
            script = lambda ctx: {'type': 'tool_calls', 'calls': [{'name': name, 'arguments': args}]}
            result = dialog.run(self.scope(), '进度', script)
            self.assertEqual(result['error_code'], 'TOOL_REJECTED')
            self.assertEqual(result['tool_results'], [])

    def test_missing_tools_invalid_claims_and_free_text_rejected(self):
        self.assertEqual(dialog.run(self.scope(), '进度', lambda ctx: {'type': 'final', 'claim_ids': []})['error_code'], 'RESULT_INCOMPLETE')
        for final in ({'type': 'final', 'claim_ids': ['fabricated']},
                      {'type': 'final', 'claim_ids': []},
                      {'type': 'final', 'answer': '已解除风险', 'claim_ids': []}):
            script = lambda ctx: dialog.mock_transport(ctx) if not ctx['completed_tools'] else final
            result = dialog.run(self.scope(), '进度', script)
            self.assertIn(result['error_code'], ('CLAIM_INVALID', 'RESPONSE_INVALID'))
            self.assertNotIn('已解除风险', result['answer'])

    def test_duplicate_calls_cached_and_counted(self):
        counter = [0]

        def script(ctx):
            counter[0] += 1
            if counter[0] <= 2:
                return {'type': 'tool_calls', 'calls': [{'name': 'get_conflict_progress', 'arguments': {}}]}
            return dialog.mock_transport(ctx)

        original = tools.invoke_tool
        with patch('conflict_dialog.tools.invoke_tool', wraps=original) as invoked:
            result = dialog.run(self.scope(), '进度', script)
        self.assertEqual(result['status'], 'advisory')
        self.assertEqual(result['tool_attempts'], 2)
        self.assertEqual(invoked.call_count, 1)
        self.assertTrue(any(t.get('cached') for t in result['trace']))

    def test_tool_and_round_budgets(self):
        for count, attempts in [(6, 6), (1, 3)]:
            response = {'type': 'tool_calls', 'calls': [{'name': 'get_conflict_progress', 'arguments': {}}] * count}
            result = dialog.run(self.scope(), '进度', lambda ctx: response)
            self.assertEqual(result['error_code'], 'BUDGET_EXCEEDED')
            self.assertEqual(result['tool_attempts'], attempts)

    def test_bytes_and_clock_budgets(self):
        result = dialog.run(self.scope(), '进度', lambda ctx: {'type': 'final', 'extra': 'x' * 16001})
        self.assertEqual(result['error_code'], 'BUDGET_EXCEEDED')
        ticks = iter([0, 0, 21])
        result = dialog.run(self.scope(), '进度', clock=lambda: next(ticks))
        self.assertEqual(result['error_code'], 'BUDGET_EXCEEDED')

    def test_tool_failure_and_script_failure(self):
        with patch('conflict_dialog.tools.invoke_tool', side_effect=c.ApiError(503, 'TOOL_FAILED', 'secret')):
            result = dialog.run(self.scope(), '进度')
        self.assertEqual(result['error_code'], 'TOOL_FAILED')
        self.assertNotIn('secret', json.dumps(result))
        script = Mock(side_effect=RuntimeError('secret'))
        self.assertEqual(dialog.run(self.scope(), '进度', script)['error_code'], 'SCRIPT_FAILED')

    def test_tool_result_byte_budget(self):
        original = tools.invoke_tool

        def large(*args):
            value = original(*args)
            value['fault_injected_padding'] = 'x' * 32001
            return value

        with patch('conflict_dialog.tools.invoke_tool', side_effect=large):
            result = dialog.run(self.scope(), '进度')
        self.assertEqual(result['error_code'], 'BUDGET_EXCEEDED')
        self.assertEqual(result['tool_results'], [])

    def test_mutable_transport_cannot_change_host_claims(self):
        def script(ctx):
            if ctx['completed_tools']:
                ctx['claim_catalogue'][0]['text'] = '已经安全'
                ctx['tool_results'][0]['object_id'] = 'O999999'
            return dialog.mock_transport(ctx)

        result = dialog.run(self.scope(), '进度', script)
        self.assertEqual(result['status'], 'advisory')
        self.assertNotIn('已经安全', result['answer'])
        self.assertEqual(result['tool_results'][0]['object_id'], self.ids['missing_field'])

    def test_wrong_request_citation_rejected(self):
        original = tools.invoke_tool

        def wrong(*args):
            value = copy.deepcopy(original(*args))
            value['citations'][0]['request_id'] = 'OTHER'
            return value

        with patch('conflict_dialog.tools.invoke_tool', side_effect=wrong):
            result = dialog.run(self.scope(), '进度')
        self.assertEqual(result['error_code'], 'CITATION_INVALID')

    def test_final_recheck_config_and_deadline(self):
        scope = self.scope('pending')

        def changed(ctx):
            if ctx['completed_tools']:
                c.RULE = 'changed_for_test'
            return dialog.mock_transport(ctx)

        with patch('conflict.RULE', c.RULE):
            result = dialog.run(scope, '结束条件', changed)
        self.assertEqual(result['error_code'], 'CONTEXT_STALE')
        future = (c.timestamp(self.pack['confirm_by']) + tools.timedelta(seconds=1)).isoformat()

        def expired(ctx):
            if ctx['completed_tools']:
                with patch('conflict.now', return_value=future):
                    tools.validate_current(scope)
            return dialog.mock_transport(ctx)

        self.assertEqual(dialog.run(scope, '结束条件', expired)['error_code'], 'DEADLINE_EXPIRED')

    def test_trace_and_claim_refs_are_request_bound(self):
        result = dialog.run(self.scope(request='BOUND31'), '依据和责任')
        refs = {dialog.citation_key(r) for tool in result['tool_results'] for r in tool['citations']}
        self.assertTrue(all(r.startswith('BOUND31/conflict/' + self.ids['missing_field'] + '/') and r in refs
                            for claim in result['claim_citations'] for r in claim['citations']))
        self.assertEqual(result['trace'][0]['event'], 'route')
        self.assertEqual(result['trace'][-1]['event'], 'final')
        self.assertFalse(result['content_verified'])


if __name__ == '__main__':
    unittest.main()
