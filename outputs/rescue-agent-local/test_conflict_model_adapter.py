import json
import unittest
from unittest.mock import patch
import test_conflict_tools as fixtures
from test_model_adapter import wire, call
import conflict_model_adapter as adapter
import conflict_model_loop as loop


class ConflictAdapterTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ConflictToolTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ConflictToolTests.tearDownClass.__func__)
    setUp = fixtures.ConflictToolTests.setUp
    scope = fixtures.ConflictToolTests.scope

    def test_c09_replays_raw_and_fenced_final_answers(self):
        raw = json.dumps({
            'answer': '合成观测仍在跟踪，缺少现场复核。注意人员安全。',
            'citations': ['T1', 'T2', 'T3'],
        }, ensure_ascii=False)
        fenced = '```json\n' + raw + '\n```'
        for content, expected in ((fenced, 'human_review'), (raw, 'advisory')):
            with self.subTest(expected=expected):
                payloads = []

                def send(payload, timeout):
                    payloads.append(payload)
                    if len(payloads) == 1:
                        names = ('get_conflict_progress', 'get_conflict_closure_readiness',
                                 'get_conflict_evidence')
                        return wire({'role': 'assistant', 'tool_calls': [
                            call(name, str(i)) for i, name in enumerate(names)]}, 'tool_calls')
                    return wire({'role': 'assistant', 'content': content})

                before = self.db.read_bytes()
                result = adapter.run(self.scope(), 'evidence', send)
                self.assertEqual(result['status'], expected)
                self.assertEqual(self.db.read_bytes(), before)
                self.assertEqual(len(payloads), 2)
                self.assertEqual(payloads[-1]['response_format'], {'type': 'json_object'})
                self.assertIn('终答直接输出一个裸 JSON 对象，以 { 开头、以 } 结尾。'
                              '禁止 Markdown 代码块、反引号及对象前后说明。', payloads[-1]['messages'][0]['content'])
                if expected == 'human_review':
                    self.assertEqual(result['stop'], 'MODEL_ANSWER_JSON')
                    self.assertNotIn('answer', result)

    def test_protocol_roles_citations_and_anonymous_scope(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            self.assertLessEqual(timeout, 8)
            if len(sent) == 1:
                return wire({'role':'assistant', 'tool_calls':[
                    call(name, 'P'+str(i)) for i,name in enumerate(loop.REQUIRED['progress'])]}, 'tool_calls')
            return wire({'role':'assistant','content':json.dumps({
                'answer':'合成跟踪未结束，仍缺现场复核。注意人员安全。', 'citations':['T1','T2']})})
        before = self.db.read_bytes()
        result = adapter.run(self.scope(), 'progress', send)
        self.assertEqual(result['status'], 'advisory')
        self.assertFalse(result['model_connected'])
        self.assertEqual(len(result['trace']['api_calls']), 2)
        self.assertEqual([m['role'] for m in sent[-1]['messages']],
                         ['system','user','assistant','tool','tool'])
        system = sent[-1]['messages'][0]['content']
        for boundary in ('不推断归档动作', '分别说明事实复核与现场复核',
                         'observation是观察记录', '阻断结束的原因',
                         '答复正文不写通知发送、收到状态、未完成数量和责任登记',
                         '事实复核单独说明；现场复核只选一个位置说明',
                         '只说明该类型记录的有无'):
            self.assertIn(boundary, system, msg=f'Missing answer boundary: {boundary}')
        self.assertNotIn('程序会根据工具字段补充模拟通知', system)
        self.assertNotIn(self.ids['missing_field'], json.dumps(sent))
        outbound = [json.loads(message['content'])['result']['data']
                    for message in sent[-1]['messages'] if message['role'] == 'tool']
        self.assertTrue(all('notifications' not in item and 'responsibility' not in item
                            for item in outbound))
        self.assertTrue(all(stage['stage'] not in {'notify', 'feedback'}
                            for item in outbound for stage in item.get('stages', [])))
        self.assertIn('模拟通知待发送。当前未确认收到。', result['answer'])
        self.assertEqual(before, self.db.read_bytes())

    def test_invalid_json_timeout_and_write_tool_fail_closed(self):
        replies = [lambda *a: wire({'role':'assistant','content':'invalid json'}),
                   lambda *a: wire({'role':'assistant','tool_calls':[call('confirm_tracking_closure')]}, 'tool_calls')]
        def timeout(*args):
            raise TimeoutError()
        for send in replies + [timeout]:
            result = adapter.run(self.scope(), 'progress', send)
            self.assertEqual(result['status'], 'human_review')
            self.assertEqual(len(result['trace']['api_calls']), 1)

    def test_invalid_scope_never_calls_transport(self):
        scope = self.scope()
        with patch('conflict.AREA', {'record_version':999}):
            calls = []
            result = adapter.run(scope, 'progress', lambda *a: calls.append(1))
        self.assertEqual(result['status'], 'human_review')
        self.assertEqual(calls, [])

    def test_json_failure_diagnostics_are_redacted_without_retry(self):
        cases = [
            ('SECRET not json', 'syntax'),
            ('{"answer":"SECRET","answer":"other","citations":[]}', 'duplicate_key'),
            ('{"answer":"SECRET","citations":[NaN]}', 'non_finite_number'),
        ]
        for content, category in cases:
            with self.subTest(category=category):
                sent = []
                before = self.db.read_bytes()
                def send(payload, timeout):
                    sent.append(payload)
                    return wire({'role':'assistant', 'content':content})
                result = adapter.run(self.scope(), 'progress', send)
                self.assertEqual(result['status'], 'human_review')
                self.assertEqual(result['stop'], 'MODEL_ANSWER_JSON')
                self.assertNotIn('answer', result)
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0]['response_format'], {'type':'json_object'})
                self.assertEqual(result['trace']['api_calls'][0].get('json_failure'), category)
                self.assertNotIn('SECRET', json.dumps(result))
                self.assertEqual(before, self.db.read_bytes())
