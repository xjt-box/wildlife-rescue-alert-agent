"""Opt-in local synthetic conflict model demo; no daily database or business routes."""
import argparse
import json
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import conflict_model_adapter as adapter
import conflict_model_loop as loop
import conflict_model_projection as projection
import conflict_tools as tools
from conflict_dialog_server import source_record
from model_adapter import HttpReply, configured_transport, strict_json
from server import Handler, STATIC
from storage import ApiError
from conflict_model_references import ReferenceStore


def fail(code, message, status=422):
    raise ApiError(status, code, message)


def mock_send(payload, timeout):
    """Scripted protocol demonstration, explicitly not model inference."""
    results = [strict_json(m['content']) for m in payload['messages'] if m['role']=='tool']
    if not results:
        question = strict_json(payload['messages'][1]['content'])['question']
        key = next(k for k,v in adapter.QUESTIONS.items() if v==question)
        message = {'role':'assistant','tool_calls':[
            {'id':'mock_'+str(i), 'type':'function', 'function':{'name':name,'arguments':'{}'}}
            for i,name in enumerate(loop.REQUIRED[key])]}
        finish = 'tool_calls'
    else:
        data = [r['result']['data'] for r in results]
        d = data[0]; closure = d['closure_readiness']
        state = {'already_closed':'已结束', 'requires_fresh_review':'重开后需要新的现场复核',
                 'blocked':'仍跟踪，存在阻断', 'awaiting_human_confirmation':'建议待人工确认',
                 'human_review_required':'需人工核对'}[closure['current_interpretation']]
        answer = '本地脚本模拟：'+state+'。人员安全需人工核对。结束记录不代表永久安全。'
        answer += ' 当前结构化条件：'+json.dumps(closure,ensure_ascii=False)
        message = {'role':'assistant','content':json.dumps(
            {'answer':answer,'citations':[r['evidence_id'] for r in results]},ensure_ascii=False)}
        finish = 'stop'
    return HttpReply(200,json.dumps({'choices':[{'finish_reason':finish,'message':message}]}).encode())


class ModelHandler(Handler):
    def route(self, write):
        parsed = urlsplit(self.path)
        if parsed.query:
            fail('INVALID_QUERY','不接受额外查询参数。')
        path = parsed.path
        prefix = r'/api/conflict-model/(O\d{6,})'
        query = re.fullmatch(prefix+r'/query',path)
        basis = re.fullmatch(prefix+r'/basis',path)
        reference = re.fullmatch(prefix+r'/references/([a-f0-9]{32})/([TR][1-9]\d*)',path)
        s = self.server
        if write:
            if not query:
                fail('READ_ONLY','专用合成演示不提供业务写入。',403)
            if self.headers.get('Content-Type','').split(';')[0].strip()!='application/json':
                fail('JSON_REQUIRED','请提交JSON对象。',415)
            try:
                length = int(self.headers.get('Content-Length','0'))
                if not 0 < length <= 1024:
                    raise ValueError()
                body = strict_json(self.rfile.read(length))
                if (type(body) is not dict or set(body)!={'question','client_request_id'}
                    or not isinstance(body['question'],str) or body['question'] not in adapter.QUESTIONS
                    or not isinstance(body['client_request_id'],str)
                    or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',body['client_request_id'])):
                    raise ValueError()
            except (ValueError,UnicodeDecodeError):
                fail('INVALID_BODY','请选择固定问题，并提供有效请求标识。')
            scope = tools.bind_scope(s.db_path,query[1],self.request_id,s.fixture_root)
            if not s.query_lock.acquire(blocking=False):
                fail('QUERY_BUSY','已有查询正在进行，请等待完成；不会自动重试。',409)
            try:
                if s.model_attempts >= 72:
                    fail('SESSION_BUDGET','本次演示会话的调用额度已用完。',429)
                attempts = 0
                def send(payload, timeout):
                    nonlocal attempts
                    if attempts >= 3 or s.model_attempts >= 72:
                        fail('MODEL_CALL_BUDGET','调用额度已用完，请人工核对。',429)
                    attempts += 1
                    s.model_attempts += 1
                    return s.send_model(payload, timeout)
                result = adapter.run(scope,body['question'],send,model=s.model_name,remote=s.remote)
                response = {'request_id':self.request_id,'client_request_id':body['client_request_id'],
                    'object_id':query[1],'question':body['question'],'data':result,
                    'session_attempts':s.model_attempts,'session_limit':72}
                if result['status']=='advisory':
                    response['references'] = s.references.create(scope,result['trace']['tool_bindings'])
                self.reply(200,response)
            finally:
                s.query_lock.release()
        elif path=='/api/conflict-model/health':
            self.reply(200,{'read_only':True,'synthetic_only':True,'model_connected':False,
                'model_mode':'remote_chat_completions' if s.remote else 'mock_chat_completions',
                'model_usage_billed':s.remote,'model_pricing_known':False,
                'session_attempts':s.model_attempts,'session_limit':72,'request_limit':3})
        elif path=='/api/conflict-model/observations':
            for scene in s.scenes:
                tools.bind_scope(s.db_path,scene['public_id'],self.request_id,s.fixture_root)
            self.reply(200,{'data':s.scenes})
        elif basis:
            scope = tools.bind_scope(s.db_path,basis[1],self.request_id,s.fixture_root)
            data = projection.build(scope,'evidence')
            refs = s.references.create(scope,[])
            self.reply(200,{'object_id':basis[1],'data':data,'references':refs})
        elif reference:
            self.reply(200,{'data':s.references.read(reference[1],reference[2],reference[3])})
        else:
            assets = {'/':('conflict-model.html','text/html; charset=utf-8'),
                '/conflict-model.js':('conflict-model.js','text/javascript; charset=utf-8'),
                '/conflict-model.css':('conflict-model.css','text/css; charset=utf-8')}
            if path not in assets:
                fail('NOT_FOUND','页面不存在。',404)
            name,mime = assets[path]
            self.send_bytes(200,(STATIC/name).read_bytes(),mime)


def make_server(pack, port=8804, root=tools.FIXTURE_ROOT, *, remote=False):
    if remote not in (True,False):
        raise ValueError('Explicit remote flag required')
    for scene in pack['scenarios']:
        tools.bind_scope(pack['database'],scene['public_id'],'STARTUP_CHECK',root)
    if remote:
        send,model,connected,_ = configured_transport()
        if not connected:
            fail('MODEL_NOT_CONFIGURED','真实模式配置不完整；未启动或回退模拟。',403)
    else:
        send,model = mock_send,'local-mock-model'
    service = ThreadingHTTPServer(('127.0.0.1',port),ModelHandler)
    service.db_path,service.fixture_root = Path(pack['database']),Path(root)
    service.scenes = [{'public_id':r['public_id'],'label':r['label']} for r in pack['scenarios']]
    service.send_model,service.model_name,service.remote = send,model,remote
    service.query_lock,service.model_attempts = threading.Lock(),0
    service.references = ReferenceStore()
    return service


def main():
    parser = argparse.ArgumentParser(description='独立合成预警模型演示，默认本地模拟')
    parser.add_argument('--port',type=int,default=8804)
    parser.add_argument('--remote',action='store_true',help='显式开启真实模型；每次查询可能计费')
    args = parser.parse_args()
    pack = tools.create_fixture()
    service = make_server(pack,args.port,remote=args.remote)
    print(json.dumps({'url':f'http://127.0.0.1:{service.server_port}',
        'mode':'remote_chat_completions' if args.remote else 'mock_chat_completions',
        'session_limit':72,'request_limit':3}),flush=True)
    try:
        service.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.server_close()


if __name__=='__main__':
    main()
