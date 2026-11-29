"""Explicit bounded Bailian evaluation over fresh synthetic fixtures only."""
import argparse
import hashlib
import json
from pathlib import Path
import conflict_benchmark as benchmark
import conflict_model_adapter as adapter
import conflict_model_projection as projection
import conflict_tools as tools
from model_adapter import configured_transport
from storage import ApiError


def require_remote(enabled, configured):
    if enabled is not True or configured is not True:
        raise ValueError('Explicit remote mode and complete configuration required')


class Budget:
    def __init__(self, send, limit=72):
        self.send, self.limit, self.used = send, limit, 0

    def request(self):
        used = 0
        def send(payload, timeout):
            nonlocal used
            if used >= 3 or self.used >= self.limit:
                raise ApiError(429, 'EVALUATION_CALL_BUDGET', '评估调用预算已用完。')
            used += 1
            self.used += 1
            return self.send(payload, timeout)
        return send


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--remote', action='store_true')
    parser.add_argument('--expected-model')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output already exists; preserve previous attempts')
    if not args.remote:
        parser.error('Explicit --remote required')
    send, model, remote, mode = configured_transport()
    require_remote(args.remote, remote)
    if args.expected_model and model != args.expected_model:
        parser.error('Configured model does not match the expected model')
    budget = Budget(send)
    report = {'mode':mode, 'configured_model':model, 'benchmark_sha256':benchmark.SPEC_SHA,
              'semantic_review':'pending', 'max_business_requests':24,
              'max_api_attempts':72, 'automatic_retry':False, 'results':[]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        report['api_attempts'] = budget.used
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    save()
    for case in benchmark.load_cases():
        for repetition in (1,2):
            if budget.used >= budget.limit:
                break
            prepared = benchmark.prepare(case, args.root)
            db = prepared['db']; before = hashlib.sha256(db.read_bytes()).hexdigest()
            request_id = 'CONFLICT_' + case['id'] + '_' + str(repetition)
            with prepared['time_context']():
                scope = tools.bind_scope(db, prepared['object_id'], request_id, args.root)
                projected = projection.build(scope, case['question'])
                benchmark.check_state(case['id'], projected)
                result = adapter.run(scope, case['question'], budget.request(), model=model, remote=True,
                                     evaluation=True)
            after = hashlib.sha256(db.read_bytes()).hexdigest()
            row = {'case_id':case['id'], 'repetition':repetition, 'request_id':request_id,
                   'projection':projected, 'result':result,
                   'database_before':before, 'database_after':after,
                   'engineering_pass':result['status']=='advisory' and before==after}
            report['results'].append(row)
            save()
            print(case['id'], repetition, result['status'], result['stop'], flush=True)
            if before != after:
                raise RuntimeError('Read-only boundary violated')
    report['completed_business_requests'] = len(report['results'])
    report['engineering_passes'] = sum(r['engineering_pass'] for r in report['results'])
    report['total_tokens'] = sum(call.get('usage',{}).get('total_tokens',0)
        for row in report['results'] for call in row['result']['trace']['api_calls'] if call.get('usage'))
    save()


if __name__ == '__main__':
    main()
