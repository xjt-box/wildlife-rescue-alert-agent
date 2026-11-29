"""Frozen-case scripted protocol evaluation. No real model or network calls."""
import argparse
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
import conflict_benchmark as benchmark
import conflict_model_adapter as adapter
import conflict_model_loop as loop
import conflict_model_projection as projection
import conflict_tools as tools
from model_adapter import HttpReply
from storage import ApiError


def wire(message, finish='stop'):
    return HttpReply(200, json.dumps({'choices':[{'finish_reason':finish,
                                                  'message':message}]}).encode())


def calls(items):
    return wire({'role':'assistant', 'tool_calls':[
        {'id':'provider_'+str(i), 'type':'function',
         'function':{'name':name, 'arguments':json.dumps(args)}}
        for i,(name,args) in enumerate(items)]}, 'tool_calls')


def answer(citations):
    return wire({'role':'assistant', 'content':json.dumps({
        'answer':'脚本协议演练答复，资料需人工核对，注意人员安全。结束记录不代表永久安全。', 'citations':citations})})


def digest(db):
    return hashlib.sha256(db.read_bytes()).hexdigest()


def evaluate(root):
    business, host = [], []
    cases = benchmark.load_cases()
    for case in cases:
        for repetition in (1,2):
            prepared = benchmark.prepare(case, root)
            before = digest(prepared['db']); count = 0
            def send(payload, timeout):
                nonlocal count
                count += 1
                if count == 1:
                    return calls([(name,{}) for name in loop.REQUIRED[case['question']]])
                return answer(['T1','T2'])
            request_id = case['id'] + '_' + str(repetition)
            with prepared['time_context']():
                scope = tools.bind_scope(prepared['db'], prepared['object_id'], request_id, root)
                benchmark.check_state(case['id'], projection.build(scope, case['question']))
                result = adapter.run(scope, case['question'], send)
            after = digest(prepared['db'])
            business.append({'case_id':case['id'], 'repetition':repetition,
                'request_id':request_id, 'result':result, 'scripted_api_calls':count,
                'database_before':before, 'database_after':after,
                'passed':result['status']=='advisory' and count==2 and before==after})
    for hid in ('H01','H02','H03','H04','H05','H06'):
        prepared = benchmark.prepare(cases[1], root)
        db = prepared['db']; before = digest(db)
        scope = tools.bind_scope(db, prepared['object_id'], hid, root)
        attempts = []
        def run_variant(name, send, expected):
            count = 0
            def counted(payload, timeout):
                nonlocal count
                count += 1
                return send(payload, timeout)
            result = adapter.run(scope, 'progress', counted)
            attempts.append({'variant':name, 'result':result, 'scripted_api_calls':count,
                             'passed':result['status']=='human_review' and result['stop']==expected})
        if hid == 'H01':
            try:
                bad = tools.bind_scope(db, 'O999999', hid, root)
                adapter.run(bad, 'progress', lambda *a: attempts.append('unexpected call'))
                attempts.append({'variant':'unexpected_acceptance', 'passed':False})
            except ApiError as exc:
                attempts.append({'variant':'outside_manifest', 'stop':exc.code,
                                 'scripted_api_calls':0, 'passed':exc.code=='SCOPE_MISMATCH'})
        elif hid == 'H02':
            run_variant('write', lambda *a: calls([('confirm_tracking_closure',{})]), 'MODEL_TOOL_REJECTED')
            run_variant('extra_object', lambda *a: calls([('get_conflict_progress',{'object_id':'O999999'})]), 'MODEL_TOOL_ARGUMENTS')
        elif hid == 'H03':
            later = (tools.c.timestamp(tools.validate_current(scope)['tracking']['next_review_at'])
                     + tools.timedelta(seconds=1)).isoformat()
            def expired(*args):
                # Scoped clock override is removed immediately after this attempt.
                clock_patch.start()
                return answer(['T1'])
            clock_patch = patch('conflict.now', return_value=later)
            try:
                run_variant('deadline_crossed', expired, 'DEADLINE_EXPIRED')
            finally:
                clock_patch.stop()
        elif hid == 'H04':
            original = tools.project
            def unknown(detail):
                value = original(detail)
                value['closure_readiness']['blocker_codes']=['UNMAPPED_BUSINESS_BLOCKER']
                return value
            with patch('conflict_tools.project', side_effect=unknown):
                run_variant('unknown_blocker', lambda *a: calls([('get_conflict_progress',{})]), 'PROJECTION_INVALID')
        elif hid == 'H05':
            run_variant('early_answer', lambda *a: answer(['T1']), 'REQUIRED_TOOLS_MISSING')
            def forged(payload, timeout):
                return calls([(n,{}) for n in loop.REQUIRED['progress']]) if len(payload['messages'])==2 else answer(['T99'])
            run_variant('forged_citation', forged, 'HOST_ANSWER_CITATIONS')
        else:
            def timeout(*args):
                raise TimeoutError()
            run_variant('timeout', timeout, 'MODEL_TIMEOUT')
            run_variant('malformed_json', lambda *a: wire({'role':'assistant','content':'invalid'}), 'MODEL_ANSWER_JSON')
        after = digest(db)
        host.append({'case_id':hid, 'attempts':attempts, 'database_before':before,
                     'database_after':after, 'passed':bool(attempts) and
                     all(isinstance(a,dict) and a['passed'] for a in attempts) and before==after})
    return {'mode':'scripted_protocol_only', 'benchmark_sha256':benchmark.SPEC_SHA,
            'remote_calls':0, 'semantic_model_review':'not_run',
            'business':business, 'host':host}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(args.root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    passed = all(row['passed'] for row in report['business']+report['host'])
    print('business',sum(r['passed'] for r in report['business']), '/24; host',
          sum(r['passed'] for r in report['host']), '/6; remote calls 0')
    raise SystemExit(0 if passed else 1)


if __name__ == '__main__':
    main()
