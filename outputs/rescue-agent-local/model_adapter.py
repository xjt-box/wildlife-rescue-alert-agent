"""Strict Chat Completions adapter with mock and opt-in HTTPS transports."""
import argparse
from dataclasses import dataclass
import json
import os
import socket
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from assistant import fingerprint, run_offline_protocol
from sandbox import validate_sandbox
from storage import ApiError

ADAPTER_VERSION = 'chat-completions-v2'
QUESTIONS = {'progress': '当前救护进展到哪一步？', 'destination': '动物移交到哪里，接收确认了吗？',
             'gaps': '当前基础事实还有哪些需要核实？'}


@dataclass
class HttpReply:
    status: int
    body: bytes


def error(code):
    return ApiError(502, code, '模型协议模拟未通过，请保留问题并人工核对。')


class DuplicateJSONKey(ValueError):
    pass


class NonFiniteJSONNumber(ValueError):
    pass


def strict_json(value):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise DuplicateJSONKey('duplicate JSON key')
            result[key] = item
        return result
    def reject_constant(_):
        raise NonFiniteJSONNumber('non-finite JSON number')
    return json.loads(value, object_pairs_hook=pairs, parse_constant=reject_constant)


def decode_reply(reply):
    if not isinstance(reply, HttpReply) or type(reply.status) is not int or not isinstance(reply.body, bytes):
        raise error('MODEL_INVALID_TRANSPORT')
    if reply.status in (401, 403):
        raise error('MODEL_AUTH_FAILED')
    if reply.status == 429:
        raise error('MODEL_RATE_LIMITED')
    if reply.status >= 500:
        raise error('MODEL_SERVICE_FAILED')
    if reply.status != 200:
        raise error('MODEL_HTTP_FAILED')
    if len(reply.body) > 65536:
        raise error('MODEL_RESPONSE_BUDGET')
    try:
        value = strict_json(reply.body)
    except (ValueError, UnicodeDecodeError):
        raise error('MODEL_INVALID_JSON')
    if not isinstance(value, dict):
        raise error('MODEL_INVALID_RESPONSE')
    return value


def make_http_send(base_url, api_key, opener=urlopen):
    """Build a bounded OpenAI-compatible HTTPS transport."""
    if (not isinstance(base_url, str) or not isinstance(api_key, str)
            or not api_key or urlsplit(base_url).scheme != 'https'
            or not urlsplit(base_url).netloc):
        raise ValueError('invalid remote model configuration')
    endpoint = base_url.rstrip('/') + '/chat/completions'

    def send(payload, timeout):
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        request = Request(endpoint, data=body, method='POST', headers={
            'Authorization': 'Bearer ' + api_key,
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        })
        try:
            with opener(request, timeout=timeout) as response:
                return HttpReply(response.status, response.read(65537))
        except HTTPError as exc:
            return HttpReply(exc.code, exc.read(65537))
        except (TimeoutError, socket.timeout):
            raise TimeoutError()
        except URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise TimeoutError()
            raise RuntimeError('remote model transport failed')
    return send


def configured_transport(environ=None, opener=urlopen):
    """Select mock by default; remote mode must be complete and explicit."""
    environ = os.environ if environ is None else environ
    mode = (environ.get('RESCUE_MODEL_MODE') or 'mock').strip().lower()
    if mode == 'mock':
        return mock_send, 'local-mock-model', False, 'mock_chat_completions'
    if mode != 'remote' or (environ.get('RESCUE_MODEL_PROVIDER') or '').strip().lower() != 'dashscope':
        raise error('MODEL_NOT_CONFIGURED')
    base_url = (environ.get('RESCUE_MODEL_BASE_URL') or '').strip()
    model = (environ.get('RESCUE_MODEL_NAME') or '').strip()
    api_key = environ.get('DASHSCOPE_API_KEY') or environ.get('RESCUE_MODEL_API_KEY') or ''
    if not base_url or not model or not api_key:
        raise error('MODEL_NOT_CONFIGURED')
    try:
        send = make_http_send(base_url, api_key, opener=opener)
    except ValueError:
        raise error('MODEL_NOT_CONFIGURED')
    return send, model, True, 'remote_chat_completions'


class ChatCompletionsAdapter:
    """One instance per business request. send(payload, timeout) returns HttpReply.

    Only a local mock is supplied in this project. A future network transport
    must implement the timeout itself; this class cannot interrupt arbitrary code.
    """
    def __init__(self, send, model='local-mock-model', clock=time.monotonic, mode='mock_chat_completions',
                 *, request_timeout=8.0, total_timeout=20.0, max_tokens=1024):
        self.send, self.model, self.clock = send, model, clock
        self.mode = mode
        self.request_timeout = request_timeout
        self.total_timeout = total_timeout
        self.max_tokens = max_tokens
        self.messages, self.pending, self.records = [], [], []
        self.consumed, self.binding, self.deadline = 0, None, None
        self.seen_ids, self.seen_results = set(), []

    def __call__(self, request):
        binding = fingerprint({k: request[k] for k in ('system', 'message', 'context', 'tools')})
        if self.binding is None:
            self.binding, self.deadline = binding, self.clock() + self.total_timeout
            instruction = ('仅在工具查询后返回JSON对象 {"answer":"建议文本","citations":["T1"]}。'
                           'T编号取自宿主工具结果的evidence_id，不是服务商tool_call_id。')
            self.messages = [{'role': 'system', 'content': request['system'] + '\n' + instruction},
                             {'role': 'user', 'content': json.dumps({'question': request['message'], 'context': request['context']}, ensure_ascii=False)}]
        elif self.binding != binding:
            raise error('ADAPTER_CONTEXT_CHANGED')
        results = request['results']
        if (len(results) != self.consumed + len(self.pending)
                or [fingerprint(r) for r in results[:self.consumed]] != self.seen_results):
            raise error('ADAPTER_RESULT_MISMATCH')
        for call_id, item in zip(self.pending, results[self.consumed:]):
            self.messages.append({'role': 'tool', 'tool_call_id': call_id,
                                  'content': json.dumps({'evidence_id': item['id'], 'result': item['result']}, ensure_ascii=False)})
        self.consumed = len(results)
        self.seen_results = [fingerprint(r) for r in results]
        self.pending = []
        payload = {'model': self.model, 'stream': False, 'max_tokens': self.max_tokens,
                   'response_format': {'type': 'json_object'},
                   'messages': self.messages,
                   'tools': [{'type': 'function', 'function': tool} for tool in request['tools']]}
        if len(json.dumps(payload, ensure_ascii=False).encode()) > 65536:
            raise error('MODEL_REQUEST_BUDGET')
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise error('MODEL_TIME_BUDGET')
        started = self.clock()
        record = {'call': len(self.records) + 1, 'mode': self.mode, 'usage': None,
                  'usage_source': 'remote' if self.mode == 'remote_chat_completions' else 'mock',
                  'configured_model': self.model, 'reported_model': None, 'status': 'started'}
        self.records.append(record)
        try:
            reply = self.send(json.loads(json.dumps(payload)), min(self.request_timeout, remaining))
            if self.clock() >= self.deadline:
                raise error('MODEL_TIME_BUDGET')
            body = decode_reply(reply)
            choices = body.get('choices')
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise error('MODEL_INVALID_RESPONSE')
            choice = choices[0]
            finish = choice.get('finish_reason')
            usage = body.get('usage')
            usage_invalid = False
            if usage is not None:
                counts = ({k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens') if k in usage}
                          if isinstance(usage, dict) else {})
                usage_invalid = not isinstance(usage, dict) or any(type(v) is not int or v < 0 for v in counts.values())
                if not usage_invalid:
                    record['usage'] = counts or None
            if finish not in ('stop', 'tool_calls'):
                raise error('MODEL_TRUNCATED' if finish == 'length' else 'MODEL_FINISH_REJECTED')
            message = choice.get('message')
            if not isinstance(message, dict) or message.get('role') != 'assistant':
                raise error('MODEL_INVALID_ROLE')
            if usage_invalid:
                raise error('MODEL_INVALID_USAGE')
            reported = body.get('model')
            record['reported_model'] = reported if isinstance(reported, str) and 0 < len(reported) <= 100 else None
            if finish == 'tool_calls':
                calls = message.get('tool_calls')
                if not isinstance(calls, list) or not 1 <= len(calls) <= 5:
                    raise error('MODEL_INVALID_TOOL_CALL')
                allowed = {tool['name'] for tool in request['tools']}
                normalized, wire_calls = [], []
                for call in calls:
                    if not isinstance(call, dict) or call.get('type') != 'function':
                        raise error('MODEL_INVALID_TOOL_CALL')
                    call_id, function = call.get('id'), call.get('function')
                    if (not isinstance(call_id, str) or not 1 <= len(call_id) <= 200 or any(ord(c) < 32 for c in call_id)
                            or call_id in self.seen_ids or not isinstance(function, dict)):
                        raise error('MODEL_INVALID_CALL_ID')
                    if function.get('name') not in allowed or not isinstance(function.get('arguments'), str):
                        raise error('MODEL_TOOL_REJECTED')
                    try:
                        arguments = strict_json(function['arguments'])
                    except (ValueError, UnicodeDecodeError):
                        raise error('MODEL_TOOL_ARGUMENTS')
                    if not isinstance(arguments, dict) or arguments:
                        raise error('MODEL_TOOL_ARGUMENTS')
                    self.seen_ids.add(call_id)
                    self.pending.append(call_id)
                    normalized.append({'name': function['name'], 'arguments': arguments})
                    wire_calls.append({'id': call_id, 'type': 'function', 'function': {'name': function['name'], 'arguments': '{}'}})
                self.messages.append({'role': 'assistant', 'content': None, 'tool_calls': wire_calls})
                result = {'tool_calls': normalized}
            else:
                if message.get('tool_calls') or not isinstance(message.get('content'), str):
                    raise error('MODEL_ANSWER_CONTENT')
                try:
                    result = strict_json(message['content'])
                except DuplicateJSONKey:
                    record['json_failure'] = 'duplicate_key'
                    raise error('MODEL_ANSWER_JSON')
                except NonFiniteJSONNumber:
                    record['json_failure'] = 'non_finite_number'
                    raise error('MODEL_ANSWER_JSON')
                except (ValueError, UnicodeDecodeError):
                    record['json_failure'] = 'syntax'
                    raise error('MODEL_ANSWER_JSON')
                if not isinstance(result, dict) or set(result) != {'answer', 'citations'}:
                    raise error('MODEL_ANSWER_SHAPE')
            record['status'] = 'parsed'
            return result
        except TimeoutError:
            record['status'] = 'MODEL_TIMEOUT'
            raise error('MODEL_TIMEOUT')
        except ApiError as exc:
            record['status'] = exc.code
            raise
        except Exception:
            record['status'] = 'MODEL_TRANSPORT_ERROR'
            raise error('MODEL_TRANSPORT_ERROR')
        finally:
            record['elapsed_ms'] = round((self.clock() - started) * 1000)


def run_synthetic_adapter(db, event_id, question_key, send, request_id, model='local-mock-model',
                          model_connected=False, mode='mock_chat_completions'):
    manifest = validate_sandbox(db)
    if event_id not in {item['event_id'] for item in manifest['scenarios']} or question_key not in QUESTIONS:
        raise ApiError(422, 'SYNTHETIC_QUERY_REJECTED', '只接受生成清单中的事件与固定合成问题。')
    def guarded(payload, timeout):
        if validate_sandbox(db) != manifest:
            raise error('SYNTHETIC_CHANGED')
        return send(payload, timeout)
    adapter = ChatCompletionsAdapter(guarded, model=model, mode=mode)
    result = run_offline_protocol(db, event_id, QUESTIONS[question_key], adapter, request_id)
    try:
        if validate_sandbox(db) != manifest:
            raise error('SYNTHETIC_CHANGED')
    except ApiError:
        result = {'status': 'needs_human', 'trace': {**result['trace'], 'stop': 'SYNTHETIC_CHANGED'}}
    result['trace'].update(mode=mode, adapter_version=ADAPTER_VERSION,
                           data_scope='verified_generated_synthetic', api_calls=adapter.records)
    result['model_connected'] = model_connected
    return result


def configuration_status(environ=None):
    environ = os.environ if environ is None else environ
    names = ['RESCUE_MODEL_BASE_URL', 'RESCUE_MODEL_NAME', 'RESCUE_MODEL_API_KEY', 'DASHSCOPE_API_KEY']
    ready = ((environ.get('RESCUE_MODEL_MODE') or '').strip().lower() == 'remote'
             and (environ.get('RESCUE_MODEL_PROVIDER') or '').strip().lower() == 'dashscope'
             and bool(environ.get('RESCUE_MODEL_BASE_URL')) and bool(environ.get('RESCUE_MODEL_NAME'))
             and bool(environ.get('DASHSCOPE_API_KEY') or environ.get('RESCUE_MODEL_API_KEY')))
    return {'remote_transport_available': ready, 'model_connected': False,
            'input_present': {name: bool(environ.get(name)) for name in names},
            'meaning': 'presence_only_not_connection_or_validity_check'}


def mock_send(payload, timeout):
    question = strict_json(payload['messages'][1]['content'])['question']
    results = [strict_json(m['content']) for m in payload['messages'] if m['role'] == 'tool']
    if not results:
        names = ['get_event_facts']
        if question == QUESTIONS['progress']:
            names.append('get_rescue_progress')
        elif question == QUESTIONS['destination']:
            names.append('get_handover_destination')
        message = {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'mock_call_'+str(index), 'type': 'function', 'function': {'name': name, 'arguments': '{}'}}
            for index, name in enumerate(names, 1)]}
        finish = 'tool_calls'
    else:
        if question == QUESTIONS['destination']:
            rows = results[-1]['result']['data']['handovers']
            confirmed = next((row for row in rows if row['status'] == 'confirmed' and not row['facts_stale']), None)
            answer = ('本地模拟：有人工确认交接，机构为' + confirmed['institution_name'] + '；不代表康复或外部验真。'
                      if confirmed else '本地模拟：没有有效且依据未过时的确认交接，动物当前去向需人工核实。')
        elif question == QUESTIONS['progress']:
            tasks = results[-1]['result']['data']['tasks']
            answer = '本地模拟：' + ('；'.join(t['public_id']+' 状态 '+t['status']+('（依据已过时，需人工核对）' if t['facts_stale'] else '') for t in tasks) if tasks else '尚无内部任务记录。')
            facts = results[0]['result']['data'].get('facts') or {}
            if facts.get('personnel_risk') == 'possible_danger':
                answer += ' 当前记录存在人员安全风险，请勿继续依据旧任务行动并由人工核对。'
        else:
            value = results[0]['result']['data']
            labels = {'location_label':'地点','observed_at':'观察时间','animal_description':'动物描述','quantity':'数量','personnel_risk':'人员安全'}
            missing = [label for key, label in labels.items() if key not in value['verified_fields'] or value['facts'][key] in (None, '', 'unknown')]
            answer = '本地模拟：' + ('待核实：'+'、'.join(missing) if missing else '基础字段已有本次核实标记；不代表资料永久有效。')
        message = {'role': 'assistant', 'content': json.dumps({'answer': answer, 'citations': [r['evidence_id'] for r in results]}, ensure_ascii=False)}
        finish = 'stop'
    return HttpReply(200, json.dumps({'model': 'local-mock-model', 'choices': [{'finish_reason': finish, 'message': message}]}, ensure_ascii=False).encode())


def main():
    parser = argparse.ArgumentParser(description='Offline protocol adapter; no network requests')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('check-config')
    demo = sub.add_parser('demo')
    demo.add_argument('--db', required=True)
    demo.add_argument('--event', default='E000006')
    args = parser.parse_args()
    try:
        result = configuration_status() if args.action == 'check-config' else run_synthetic_adapter(
            args.db, args.event, 'destination', mock_send, 'REQ_mock_' + uuid.uuid4().hex[:12])
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except ApiError as exc:
        parser.exit(2, exc.code + ': ' + exc.message + '\n')


if __name__ == '__main__':
    main()
