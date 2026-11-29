"""Conflict-only wiring to the shared strict protocol; transport is explicitly injected."""
import copy
import time
from model_adapter import ChatCompletionsAdapter
import conflict_model_loop as loop

VERSION = 'conflict-chat-completions-v1'
QUESTIONS = {'progress':'当前预警进展到哪一步？',
             'closure':'当前有哪些结束条件尚未满足？',
             'evidence':'当前依据及未完成通知责任是什么？'}


def run(scope, question, send, *, model='local-mock-model', remote=False, clock=time.monotonic,
        evaluation=False):
    mode = 'remote_chat_completions' if remote else 'mock_chat_completions'
    limits = ({'request_timeout': 85.0, 'total_timeout': 200.0, 'max_tokens': 4096}
              if evaluation and remote and model == 'kimi-k3.1-pro' else {})
    protocol = ChatCompletionsAdapter(send, model=model, mode=mode, clock=clock, **limits)
    def transport(request):
        request = copy.deepcopy(request)
        request['message'] = QUESTIONS[request['message']]
        for result in request['results']:
            data = result['result']['data']
            for field in ('notifications', 'responsibility'):
                data.pop(field, None)
            for field in ('stages', 'records'):
                if field in data:
                    data[field] = [row for row in data[field]
                                   if row['stage'] not in {'notify', 'feedback'}]
        return protocol(request)
    result = loop.run(scope, question, transport, clock=clock, total_timeout=protocol.total_timeout)
    result['model_connected'] = bool(remote and protocol.records)
    result['trace'].update({'request_id':scope.request_id, 'mode':mode,
                           'adapter_version':VERSION,
                           'api_calls':[{key:row[key] for key in (
                               'call','mode','usage','usage_source','status','elapsed_ms','json_failure') if key in row}
                               for row in protocol.records]})
    return result
