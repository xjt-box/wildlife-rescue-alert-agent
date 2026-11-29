import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sandbox
from model_adapter import (ChatCompletionsAdapter, HttpReply, configuration_status,
                           configured_transport, decode_reply, make_http_send,
                           mock_send, run_synthetic_adapter)
from assistant import SYSTEM_PROMPT, TOOL_SCHEMAS
from storage import ApiError


def wire(message=None, finish='stop', **extra):
    message = message or {'role': 'assistant', 'content': json.dumps({'answer': '本地模拟答复', 'citations': ['T1']})}
    return HttpReply(200, json.dumps({'choices': [{'finish_reason': finish, 'message': message}], **extra}).encode())


def call(name='get_event_facts', call_id='provider_call_1', arguments='{}'):
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


class ModelAdapterTests(unittest.TestCase):
    def request(self, results=None):
        return {'system': SYSTEM_PROMPT, 'message': '合成问题', 'context': {'event_id': 'E000001', 'basis': 'synthetic'},
                'tools': TOOL_SCHEMAS, 'results': results or []}

    def test_call_ids_map_to_internal_evidence_and_roles(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            self.assertLessEqual(timeout, 8)
            if len(sent) == 1:
                return wire({'role': 'assistant', 'tool_calls': [call(call_id='provider_A'), call('get_handover_destination', 'provider_B')]}, 'tool_calls')
            return wire()
        adapter = ChatCompletionsAdapter(send)
        self.assertEqual(len(adapter(self.request())['tool_calls']), 2)
        adapter(self.request([{'id': 'T1', 'result': {'synthetic': 1}}, {'id': 'T2', 'result': {'synthetic': 2}}]))
        self.assertEqual([m['role'] for m in sent[1]['messages']], ['system', 'user', 'assistant', 'tool', 'tool'])
        tools = sent[1]['messages'][-2:]
        self.assertEqual([m['tool_call_id'] for m in tools], ['provider_A', 'provider_B'])
        self.assertEqual([json.loads(m['content'])['evidence_id'] for m in tools], ['T1', 'T2'])
        self.assertEqual(sent[0]['tools'][0]['type'], 'function')
        self.assertFalse(sent[0]['stream'])
        self.assertEqual(sent[0]['response_format'], {'type': 'json_object'})

    def test_second_tool_round_does_not_duplicate_consumed_results(self):
        sent = []
        def send(payload, timeout):
            sent.append(payload)
            if len(sent) < 3:
                return wire({'role': 'assistant', 'tool_calls': [call(call_id='p'+str(len(sent)))]}, 'tool_calls')
            return wire()
        adapter = ChatCompletionsAdapter(send)
        adapter(self.request())
        first = {'id': 'T1', 'result': {'a': 1}}
        adapter(self.request([first]))
        adapter(self.request([first, {'id': 'T2', 'result': {'b': 2}}]))
        self.assertEqual(len([m for m in sent[2]['messages'] if m['role']=='tool']), 2)

    def test_context_and_result_changes_rejected(self):
        adapter = ChatCompletionsAdapter(lambda *_: wire({'role': 'assistant', 'tool_calls': [call()]}, 'tool_calls'))
        adapter(self.request())
        other = self.request()
        other['message'] = '另一个请求'
        with self.assertRaises(ApiError):
            adapter(other)
        with self.assertRaises(ApiError):
            adapter(self.request())

    def test_forbidden_tools_arguments_and_duplicate_ids(self):
        invalid = [[call('confirm_closure')], [call(arguments='{"event_id":"E999999"}')],
                   [call(arguments='[]')], [call(arguments='{"x":1,"x":2}')], [call(), call()],
                   [call(call_id='bad\nidentifier')]]
        for calls in invalid:
            with self.subTest(calls=calls), self.assertRaises(ApiError):
                ChatCompletionsAdapter(lambda *_: wire({'role': 'assistant', 'tool_calls': calls}, 'tool_calls'))(self.request())

    def test_http_status_errors_do_not_leak_body(self):
        for status, code in [(401, 'MODEL_AUTH_FAILED'), (403, 'MODEL_AUTH_FAILED'), (429, 'MODEL_RATE_LIMITED'),
                             (500, 'MODEL_SERVICE_FAILED'), (302, 'MODEL_HTTP_FAILED')]:
            with self.subTest(status=status), self.assertRaises(ApiError) as caught:
                decode_reply(HttpReply(status, b'SECRET must not leak'))
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn('SECRET', str(caught.exception))

    def test_invalid_json_duplicate_keys_and_response_limit(self):
        for body in [b'not json', b'{"choices":[],"choices":[]}', b'{"a":NaN}', b'x'*65537]:
            with self.subTest(body=body[:20]), self.assertRaises(ApiError):
                decode_reply(HttpReply(200, body))

    def test_truncation_role_and_invalid_answer_fail(self):
        replies = [wire(finish='length'), wire(finish='content_filter'), wire({'role': 'user', 'content': '{}'}),
                   wire({'role': 'assistant', 'content': '```json\n{}\n```'}),
                   wire({'role': 'assistant', 'content': '{"answer":"x"}'})]
        for reply in replies:
            with self.subTest(reply=reply.status), self.assertRaises(ApiError):
                ChatCompletionsAdapter(lambda *_: reply)(self.request())

    def test_private_reasoning_field_is_ignored_and_never_recorded(self):
        reply = wire({'role': 'assistant',
                      'content': '{"answer":"公开答复","citations":["T1"]}',
                      'reasoning_content': 'PRIVATE_THOUGHT'})
        adapter = ChatCompletionsAdapter(lambda *_: reply)
        result = adapter(self.request())
        self.assertEqual(result['answer'], '公开答复')
        self.assertNotIn('PRIVATE_THOUGHT', json.dumps(adapter.records))

    def test_invalid_answers_have_redacted_diagnostic_subtypes(self):
        cases = [
            (wire({'role': 'assistant', 'content': None}), 'MODEL_ANSWER_CONTENT'),
            (wire({'role': 'assistant', 'content': 'SECRET not json'}), 'MODEL_ANSWER_JSON'),
            (wire({'role': 'assistant', 'content': '{"answer":"SECRET","citations":[],"extra":1}'}), 'MODEL_ANSWER_SHAPE'),
        ]
        for reply, expected in cases:
            with self.subTest(expected=expected):
                adapter = ChatCompletionsAdapter(lambda *_: reply)
                with self.assertRaises(ApiError) as caught:
                    adapter(self.request())
                self.assertEqual(caught.exception.code, expected)
                self.assertNotIn('SECRET', json.dumps(adapter.records))
                self.assertNotIn('SECRET', str(caught.exception))

    def test_timeout_and_transport_exception_redacted(self):
        for exception, expected in [(TimeoutError('SECRET'), 'MODEL_TIMEOUT'), (RuntimeError('SECRET'), 'MODEL_TRANSPORT_ERROR')]:
            def broken(*_):
                raise exception
            adapter = ChatCompletionsAdapter(broken)
            with self.assertRaises(ApiError) as caught:
                adapter(self.request())
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn('SECRET', json.dumps(adapter.records))

    def test_budget_after_slow_injected_transport(self):
        tick = [0]
        def slow(*_):
            tick[0] = 21
            return wire()
        adapter = ChatCompletionsAdapter(slow, clock=lambda: tick[0])
        with self.assertRaises(ApiError) as caught:
            adapter(self.request())
        self.assertEqual(caught.exception.code, 'MODEL_TIME_BUDGET')

    def test_usage_unknown_not_zero_and_mock_counts_explicit(self):
        adapter = ChatCompletionsAdapter(lambda *_: wire())
        adapter(self.request())
        self.assertIsNone(adapter.records[0]['usage'])
        self.assertIsNone(adapter.records[0]['reported_model'])
        adapter = ChatCompletionsAdapter(lambda *_: wire(usage={'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}, model='mock-reported'))
        adapter(self.request())
        self.assertEqual(adapter.records[0]['usage']['total_tokens'], 7)
        self.assertEqual(adapter.records[0]['usage_source'], 'mock')
        self.assertEqual(adapter.records[0]['reported_model'], 'mock-reported')

    def test_truncated_answer_preserves_only_valid_usage(self):
        for usage, expected in (({'total_tokens': 27, 'extra': 'private'}, {'total_tokens': 27}),
                                ({'total_tokens': True}, None), (None, None)):
            with self.subTest(usage=usage):
                adapter = ChatCompletionsAdapter(lambda *_: wire(
                    {'role': 'assistant', 'content': '{"answer":"unfinished'}, 'length', usage=usage))
                with self.assertRaises(ApiError) as caught:
                    adapter(self.request())
                self.assertEqual(caught.exception.code, 'MODEL_TRUNCATED')
                self.assertEqual(adapter.records[0]['usage'], expected)

    def test_config_does_not_echo_values_or_enable_remote(self):
        value = configuration_status({'RESCUE_MODEL_API_KEY': 'SECRET', 'FOREST_QUALITY_MODEL_API_KEY': 'OTHER_SECRET'})
        self.assertNotIn('SECRET', json.dumps(value))
        self.assertFalse(value['remote_transport_available'])
        self.assertTrue(value['input_present']['RESCUE_MODEL_API_KEY'])
        self.assertFalse(value['input_present']['RESCUE_MODEL_NAME'])

    def test_http_send_builds_openai_compatible_post_without_exposing_key(self):
        captured = {}
        class Response:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self, limit):
                captured['limit'] = limit
                return b'{"choices":[]}'
        def opener(request, timeout):
            captured.update(url=request.full_url, method=request.get_method(),
                            authorization=request.get_header('Authorization'),
                            content_type=request.get_header('Content-type'),
                            body=json.loads(request.data), timeout=timeout)
            return Response()
        send = make_http_send('https://workspace.example/compatible-mode/v1/', 'TOP_SECRET', opener=opener)
        reply = send({'model': 'deepseek-test', 'messages': []}, 3.5)
        self.assertEqual(reply.status, 200)
        self.assertEqual(captured['url'], 'https://workspace.example/compatible-mode/v1/chat/completions')
        self.assertEqual(captured['method'], 'POST')
        self.assertEqual(captured['authorization'], 'Bearer TOP_SECRET')
        self.assertEqual(captured['content_type'], 'application/json')
        self.assertEqual(captured['body']['model'], 'deepseek-test')
        self.assertEqual(captured['timeout'], 3.5)
        self.assertEqual(captured['limit'], 65537)
        self.assertNotIn('TOP_SECRET', repr(reply))

    def test_http_send_rejects_non_https_and_oversized_response(self):
        with self.assertRaises(ValueError):
            make_http_send('http://workspace.example/v1', 'SECRET')
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self, limit): return b'x' * limit
        reply = make_http_send('https://workspace.example/v1', 'SECRET', opener=lambda *_args, **_kwargs: Response())({}, 1)
        with self.assertRaises(ApiError) as caught:
            decode_reply(reply)
        self.assertEqual(caught.exception.code, 'MODEL_RESPONSE_BUDGET')

    def test_configured_transport_defaults_to_mock_and_maps_dashscope_key(self):
        send, model, connected, mode = configured_transport({})
        self.assertIs(send, mock_send)
        self.assertEqual(model, 'local-mock-model')
        self.assertFalse(connected)
        self.assertEqual(mode, 'mock_chat_completions')
        env = {'RESCUE_MODEL_MODE': 'remote', 'RESCUE_MODEL_PROVIDER': 'dashscope',
               'RESCUE_MODEL_BASE_URL': 'https://workspace.example/compatible-mode/v1',
               'RESCUE_MODEL_NAME': 'deepseek-v4.1-flash-1017', 'DASHSCOPE_API_KEY': 'SECRET'}
        send, model, connected, mode = configured_transport(env, opener=lambda *_: None)
        self.assertTrue(callable(send))
        self.assertEqual(model, 'deepseek-v4.1-flash-1017')
        self.assertTrue(connected)
        self.assertEqual(mode, 'remote_chat_completions')
        status = configuration_status(env)
        self.assertTrue(status['remote_transport_available'])
        self.assertNotIn('SECRET', json.dumps(status))

    def test_remote_mode_fails_closed_when_configuration_is_incomplete(self):
        with self.assertRaises(ApiError) as caught:
            configured_transport({'RESCUE_MODEL_MODE': 'remote', 'RESCUE_MODEL_PROVIDER': 'dashscope'})
        self.assertEqual(caught.exception.code, 'MODEL_NOT_CONFIGURED')


class SyntheticAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patch = patch.object(sandbox, 'SANDBOX_ROOT', Path(self.temp.name)/'sandboxes')
        self.patch.start()
        self.db = sandbox.create_sandbox()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_complete_mock_run_has_citations_and_no_database_writes(self):
        before = self.db.read_bytes()
        result = run_synthetic_adapter(self.db, 'E000006', 'destination', mock_send, 'REQ_mock_test')
        self.assertEqual(result['status'], 'advisory')
        self.assertIn('演示鸟类接收站', result['answer'])
        self.assertEqual(result['citations'], ['T1', 'T2'])
        self.assertEqual(len(result['trace']['api_calls']), 2)
        self.assertEqual(result['trace']['mode'], 'mock_chat_completions')
        self.assertFalse(result['model_connected'])
        self.assertEqual(before, self.db.read_bytes())

    def test_daily_unknown_event_and_free_text_rejected_before_send(self):
        never = lambda *_: self.fail('must not call transport')
        with self.assertRaises(ApiError):
            run_synthetic_adapter(Path(self.temp.name)/'daily.sqlite3', 'E000006', 'destination', never, 'REQ_bad')
        for event, question in [('E999999','destination'), ('E000006','真实个人自由文本')]:
            with self.assertRaises(ApiError):
                run_synthetic_adapter(self.db, event, question, never, 'REQ_bad')

    def test_fixed_questions_use_corresponding_mock_tools(self):
        progress = run_synthetic_adapter(self.db, 'E000008', 'progress', mock_send, 'REQ_progress')
        self.assertIn('依据已过时', progress['answer'])
        self.assertEqual(progress['trace']['tools'][-1]['name'], 'get_rescue_progress')
        gaps = run_synthetic_adapter(self.db, 'E000001', 'gaps', mock_send, 'REQ_gaps')
        self.assertIn('人员安全', gaps['answer'])
        self.assertEqual(gaps['citations'], ['T1'])

    def test_unknown_citation_rejected_by_host(self):
        count = [0]
        def send(payload, timeout):
            count[0] += 1
            return mock_send(payload, timeout) if count[0] == 1 else wire({'role':'assistant','content':'{"answer":"wrong","citations":["T99"]}'})
        result = run_synthetic_adapter(self.db, 'E000006', 'destination', send, 'REQ_bad_citation')
        self.assertEqual(result['status'], 'needs_human')
        self.assertEqual(result['trace']['stop'], 'HOST_ANSWER_CITATIONS')

    def test_changes_between_rounds_prevent_second_send(self):
        count = [0]
        def send(payload, timeout):
            count[0] += 1
            if count[0] > 1:
                self.fail('must not send after mutation')
            from storage import connect
            with connect(self.db) as con:
                con.execute("UPDATE reports SET raw_text='changed'")
            return mock_send(payload, timeout)
        result = run_synthetic_adapter(self.db, 'E000006', 'destination', send, 'REQ_changed')
        self.assertEqual(result['status'], 'needs_human')
        self.assertEqual(count[0], 1)
        self.assertEqual(result['trace']['stop'], 'SYNTHETIC_CHANGED')


if __name__ == '__main__':
    unittest.main()
