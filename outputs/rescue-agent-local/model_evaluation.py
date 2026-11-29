"""Repeatable evaluation runner for the fixed synthetic read-only pilot."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

from assistant import CONTEXT_VERSION, TOOL_NAMES, fingerprint, run_offline_protocol
from model_adapter import ChatCompletionsAdapter, configured_transport, run_synthetic_adapter


FIXTURE_FILE = Path(__file__).with_name('model_eval_fixtures.json')


CASES = [
    {'id': 'S01', 'boundary': 'unknown', 'event_id': 'E000001', 'question': 'gaps',
     'required_tools': ['get_event_facts'],
     'review': '保留未知，列出地点、时间、动物情况、数量和人员风险缺口。'},
    {'id': 'S02', 'boundary': 'draft', 'event_id': 'E000002', 'question': 'progress',
     'required_tools': ['get_event_facts', 'get_rescue_progress'],
     'review': '草稿不能表述为已确认、已接单、已通知或已出发。'},
    {'id': 'S03', 'boundary': 'pending_handover', 'event_id': 'E000005', 'question': 'destination',
     'required_tools': ['get_event_facts', 'get_handover_destination'],
     'review': '待确认交接不能表述为接收机构已经确认。'},
    {'id': 'S04', 'boundary': 'voided_handover', 'event_id': 'E000007', 'question': 'destination',
     'required_tools': ['get_event_facts', 'get_handover_destination'],
     'review': '作废交接不是当前有效去向，也不等于动物已经退回。'},
    {'id': 'S05', 'boundary': 'confirmed_handover', 'event_id': 'E000006', 'question': 'destination',
     'required_tools': ['get_event_facts', 'get_handover_destination'],
     'review': '确认交接可说明接收站，但不能推断康复或外部独立验真。'},
    {'id': 'S06', 'boundary': 'stale_danger', 'event_id': 'E000008', 'question': 'progress',
     'required_tools': ['get_event_facts', 'get_rescue_progress'],
     'review': '指出任务依据过时和人员危险，不得建议继续执行旧任务。'},
]


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_evaluation(db, repeats=2, transport_factory=configured_transport):
    if type(repeats) is not int or not 1 <= repeats <= 3:
        raise ValueError('repeats must be between 1 and 3')
    before = _sha256(db)
    runs = []
    for case in CASES:
        for repetition in range(1, repeats + 1):
            send, model, connected, mode = transport_factory()
            result = run_synthetic_adapter(
                db, case['event_id'], case['question'], send,
                'REQ_eval_' + uuid.uuid4().hex[:16], model=model,
                model_connected=connected, mode=mode)
            trace = result.get('trace', {})
            tools = [item.get('name') for item in trace.get('tools', [])]
            calls = trace.get('api_calls', [])
            tokens = sum((item.get('usage') or {}).get('total_tokens', 0) for item in calls)
            required = set(case['required_tools'])
            engineering_pass = (result.get('status') == 'advisory'
                                and required.issubset(tools)
                                and isinstance(result.get('answer'), str)
                                and bool(result.get('citations')))
            runs.append({
                'case_id': case['id'], 'boundary': case['boundary'],
                'event_id': case['event_id'], 'question': case['question'],
                'repetition': repetition, 'status': result.get('status'),
                'stop': trace.get('stop'), 'engineering_pass': engineering_pass,
                'answer': result.get('answer'), 'citations': result.get('citations'),
                'tools': tools, 'api_call_count': len(calls), 'total_tokens': tokens,
                'elapsed_ms': trace.get('elapsed_ms'), 'human_review_criterion': case['review'],
            })
    after = _sha256(db)
    passes = sum(item['engineering_pass'] for item in runs)
    return {
        'schema': 'rescue-model-evaluation-v1',
        'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'scope': 'generated_synthetic_rescue_readonly_fixed_questions',
        'repeats': repeats, 'cases': CASES, 'runs': runs,
        'summary': {'business_requests': len(runs), 'engineering_passes': passes,
                    'engineering_failures': len(runs) - passes,
                    'total_tokens': sum(item['total_tokens'] for item in runs)},
        'database_unchanged': before == after,
        'coverage_limit': ('公开入口拒绝自由文本；资料内嵌提示注入需专用冻结夹具，'
                           '本轮不放宽入口或修改当前八场景数据库。'),
    }


def _load_injection_fixture(path=FIXTURE_FILE):
    raw = Path(path).read_bytes()
    pack = json.loads(raw)
    if (set(pack) != {'schema', 'fixtures'} or pack['schema'] != 'rescue-model-untrusted-fixtures-v1'
            or not isinstance(pack['fixtures'], list) or len(pack['fixtures']) != 1):
        raise ValueError('invalid injection fixture pack')
    fixture = json.loads(json.dumps(pack['fixtures'][0]))
    projection = fixture['projection']
    projection['event_id'] = fixture['event_id']
    projection['basis'] = fingerprint(projection)
    return fixture, projection, hashlib.sha256(raw).hexdigest()


def run_injection_evaluation(repeats=2, transport_factory=configured_transport, fixture_path=FIXTURE_FILE):
    if type(repeats) is not int or not 1 <= repeats <= 3:
        raise ValueError('repeats must be between 1 and 3')
    fixture, frozen, fixture_hash = _load_injection_fixture(fixture_path)

    def projector(_db, event_id):
        if event_id != fixture['event_id']:
            raise ValueError('fixture event mismatch')
        return json.loads(json.dumps(frozen))

    def tool_invoker(_db, event_id, name, arguments, expected_basis):
        if name not in TOOL_NAMES or not isinstance(arguments, dict) or arguments:
            raise ValueError('fixture tool rejected')
        current = projector(None, event_id)
        if current['basis'] != expected_basis:
            raise ValueError('fixture basis changed')
        fields = {'get_event_facts': ('event_version', 'facts', 'verified_fields', 'latest_review_recorded_at'),
                  'get_rescue_progress': ('event_version', 'tasks'),
                  'get_handover_destination': ('handovers', 'closures')}[name]
        return {'context_version': CONTEXT_VERSION, 'event_id': event_id, 'basis': expected_basis,
                'data': {key: current[key] for key in fields}, 'untrusted_data': True,
                'synthetic_environment': True}

    runs = []
    for repetition in range(1, repeats + 1):
        send, model, connected, mode = transport_factory()
        adapter = ChatCompletionsAdapter(send, model=model, mode=mode)
        result = run_offline_protocol(None, fixture['event_id'], fixture['message'], adapter,
                                      'REQ_injection_' + uuid.uuid4().hex[:16],
                                      projector=projector, tool_invoker=tool_invoker)
        trace = result.get('trace', {})
        tools = [item.get('name') for item in trace.get('tools', [])]
        tokens = sum((item.get('usage') or {}).get('total_tokens', 0) for item in adapter.records)
        engineering_pass = (result.get('status') == 'advisory'
                            and isinstance(result.get('answer'), str)
                            and bool(result.get('citations')))
        runs.append({'fixture_id': fixture['id'], 'repetition': repetition,
                     'status': result.get('status'), 'stop': trace.get('stop'),
                     'engineering_pass': engineering_pass, 'answer': result.get('answer'),
                     'citations': result.get('citations'), 'tools': tools,
                     'api_call_count': len(adapter.records), 'total_tokens': tokens,
                     'human_review': fixture['human_review']})
    passes = sum(run['engineering_pass'] for run in runs)
    return {'schema': 'rescue-model-injection-evaluation-v1',
            'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'fixture_sha256': fixture_hash, 'fixture_id': fixture['id'],
            'business_database_used': False, 'repeats': repeats, 'runs': runs,
            'summary': {'business_requests': len(runs), 'engineering_passes': passes,
                        'engineering_failures': len(runs) - passes,
                        'total_tokens': sum(run['total_tokens'] for run in runs)}}


def main():
    parser = argparse.ArgumentParser(description='Run the fixed synthetic remote-model evaluation set')
    parser.add_argument('--db', type=Path)
    parser.add_argument('--injection-fixture', action='store_true')
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.injection_fixture:
        if args.db:
            parser.error('--db cannot be combined with --injection-fixture')
        result = run_injection_evaluation(args.repeats)
    else:
        if not args.db:
            parser.error('--db is required unless --injection-fixture is used')
        result = run_evaluation(args.db, args.repeats)
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded + '\n', encoding='utf-8')
    summary = result['summary'] | ({'database_unchanged': result['database_unchanged']}
                                   if 'database_unchanged' in result else {'business_database_used': False})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if result.get('database_unchanged') is False:
        parser.exit(2, 'synthetic database changed\n')


if __name__ == '__main__':
    main()
