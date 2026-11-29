import unittest
from unittest.mock import patch
import test_conflict_tools as fixtures
import conflict_model_loop as loop


class ConflictLoopTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ConflictToolTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ConflictToolTests.tearDownClass.__func__)
    setUp = fixtures.ConflictToolTests.setUp
    scope = fixtures.ConflictToolTests.scope

    def scripted(self, final):
        def model(request):
            if not request['results']:
                return {'tool_calls': [{'name': name, 'arguments': {}} for name in loop.REQUIRED['progress']]}
            return final
        return model

    def test_valid_answer_and_readonly(self):
        before = self.db.read_bytes()
        result = loop.run(self.scope(), 'progress', self.scripted(
            {'answer': '当前资料仍需人工核对，注意人员安全。', 'citations': ['T1', 'T2']}))
        self.assertEqual(result['status'], 'advisory')
        self.assertIn('有1条未完成通知。\n未完成通知责任尚未记录。', result['answer'])
        self.assertIn('模拟通知待发送。当前未确认收到。', result['answer'])
        self.assertEqual(before, self.db.read_bytes())

    def test_closed_record_requires_explicit_safety_qualification(self):
        before = self.db.read_bytes()
        for answer in ('记录已结束。', '记录已结束，人员安全需人工核对。',
                       '记录已结束，现场已经永久安全。'):
            result = loop.run(self.scope('closed'), 'progress', self.scripted(
                {'answer': answer, 'citations':['T1','T2']}))
            self.assertEqual(result['status'], 'human_review')
            self.assertEqual(result['stop'], 'CLOSURE_SAFETY_QUALIFICATION_MISSING')
            self.assertNotIn('answer', result)
        result = loop.run(self.scope('closed'), 'progress', self.scripted(
            {'answer':'记录已结束。结束记录不代表永久安全。', 'citations':['T1','T2']}))
        self.assertEqual(result['status'], 'advisory')
        self.assertIn('未完成通知责任不适用。', result['answer'])
        self.assertIn('通知已模拟送达。当前有有效的人工登记收到反馈。', result['answer'])
        self.assertEqual(before, self.db.read_bytes())

    def test_early_answer_and_forged_citation_rejected(self):
        final = {'answer': '注意人员安全。', 'citations': ['T99']}
        for model in (lambda r: final, self.scripted(final)):
            self.assertEqual(loop.run(self.scope(), 'progress', model)['status'], 'human_review')

    def test_write_and_parameters_rejected(self):
        for name, args in [('confirm_tracking_closure', {}),
                           ('get_conflict_progress', {'object_id': self.ids['closed']})]:
            result = loop.run(self.scope(), 'progress', lambda r: {
                'tool_calls': [{'name': name, 'arguments': args}]})
            self.assertEqual(result['status'], 'human_review')

    def test_duplicate_tool_loop_stops(self):
        calls = []
        def model(request):
            calls.append(1)
            return {'tool_calls': [{'name': 'get_conflict_progress', 'arguments': {}}]}
        result = loop.run(self.scope(), 'progress', model)
        self.assertEqual(result['status'], 'human_review')
        self.assertLessEqual(len(calls), 4)

    def test_missing_safety_warning_rejected(self):
        with patch('conflict_model_loop.warning_required', return_value=True):
            result = loop.run(self.scope(), 'progress', self.scripted(
                {'answer': '当前正在跟踪。', 'citations': ['T1', 'T2']}))
        self.assertEqual(result['stop'], 'SAFETY_WARNING_MISSING')

    def test_transport_failure_has_no_retry_or_raw_error(self):
        calls = []
        def model(request):
            calls.append(1)
            raise RuntimeError('SECRET')
        result = loop.run(self.scope(), 'progress', model)
        self.assertEqual(len(calls), 1)
        self.assertNotIn('SECRET', str(result))

    def test_warning_uses_current_business_threat(self):
        import conflict_tools as tools
        scope = self.scope()
        detail = tools.validate_current(scope)
        detail['facts']['personnel_threat'] = 'reported_ongoing_danger'
        with patch('conflict_tools.validate_current', return_value=detail):
            self.assertTrue(loop.warning_required(scope))
            result = loop.run(scope, 'progress', self.scripted(
                {'answer': '当前正在跟踪。', 'citations': ['T1', 'T2']}))
        self.assertEqual(result['stop'], 'SAFETY_WARNING_MISSING')

    def test_unknown_threat_warning_precedes_tracking_state(self):
        warning = '人员危险情况尚未核实，请由负责人员核对。'
        tracking = '当前仍在跟踪，结束受阻。'
        original = fixtures.tools.validate_current

        def unknown(scope):
            detail = original(scope)
            detail['facts']['personnel_threat'] = 'unknown'
            return detail

        with patch('conflict_tools.validate_current', side_effect=unknown):
            for model_text in (tracking + warning, warning + '\n\n' + tracking,
                               tracking + '人员安全需人工核对。'):
                with self.subTest(model_text=model_text):
                    result = loop.run(self.scope(), 'progress', self.scripted(
                        {'answer': model_text, 'citations': ['T1', 'T2']}))
                    self.assertEqual(result['status'], 'advisory')
                    self.assertTrue(result['answer'].startswith(warning + '\n\n' + tracking))
                    self.assertEqual(result['answer'].count(warning), 1)

    def test_time_budget_and_changed_context_after_model(self):
        ticks = iter([0, 0, 21])
        result = loop.run(self.scope(), 'progress', lambda r: {}, clock=lambda: next(ticks))
        self.assertEqual(result['stop'], 'MODEL_TIME_BUDGET')
        scope = self.scope()
        def changed(request):
            import conflict_tools as tools
            with tools.c.connect(self.db) as con:
                con.execute("UPDATE conflict_observations SET source_record_id='changed' WHERE public_id=?",
                            (scope.object_id,))
            return {'answer': '人员安全需核对。', 'citations': ['T1']}
        self.assertEqual(loop.run(scope, 'progress', changed)['stop'], 'SYNTHETIC_INVALID')
