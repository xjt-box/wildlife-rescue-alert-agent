"""Create a new isolated synthetic pack through existing business actions."""
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import conflict as c


def create_pack(root=None):
    root = Path(root) if root else Path(__file__).resolve().parent / 'data/conflict-demos'
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='demo-', dir=root))
    db = folder / 'conflict.sqlite3'
    c.initialize(db)
    current = c.timestamp(c.now())
    instant = (current - timedelta(minutes=5)).isoformat(timespec='seconds')
    observed = (current - timedelta(minutes=15)).isoformat(timespec='seconds')
    deadline = (current + timedelta(hours=1)).isoformat(timespec='seconds')
    confirm_by = (current + timedelta(minutes=30)).isoformat(timespec='seconds')
    traces, scenarios = [], []
    with patch('conflict.now', return_value=instant):
        for number, kind in enumerate(('missing_field', 'pending', 'closed', 'reopened'), 1):
            public_id = None

            def run(action, payload):
                nonlocal public_id
                key = 'demo-' + str(number) + '-' + str(len(traces) + 1)
                value, replayed = c.perform(db, action, public_id, payload, key, 'REQ_' + key)
                public_id = value['public_id']
                traces.append({'action': action, 'public_id': public_id, 'payload': payload, 'response': value, 'replayed': replayed})
                return value

            def detail():
                with c.connect(db) as con:
                    return c.detail(con, public_id)

            run('create', {'description': '独立合成演示：村边野猪线索 ' + str(number), 'source_type': 'patrol',
                          'source_record_id': 'DEMO28-' + kind, 'observed_at': observed, 'personnel_threat': 'unknown'})
            facts = {'observed_at': observed, 'species_status': 'verified_wild_boar', 'point_m': [350, 50],
                     'uncertainty_m': 20, 'coordinate_system': 'synthetic_local_meters',
                     'personnel_threat': 'no_current_threat_reported', 'verified_fields': sorted(c.FIELDS)}
            run('review', {'expected_version': 1, 'facts': facts, 'reviewer': '合成核实人', 'source': 'DEMO28-巡护引用', 'reason': '合成核对'})
            run('evaluate', {'expected_version': 2})
            run('draft', {'expected_version': 2, 'expected_draft_version': 0, 'evaluation_id': detail()['evaluations'][0]['id']})
            run('review_draft', {'expected_version': 2, 'expected_draft_version': 1, 'reviewer': '合成审阅人', 'note': '合成核对', 'checked_facts': True, 'checked_content': True})
            run('confirm_notification', {'expected_version': 2, 'expected_draft_version': 2, 'actor': '合成确认人', 'note': '仅本地模拟', 'checked': True})
            if kind in ('closed', 'reopened'):
                n = detail()['notifications'][0]
                run('attempt_notification', {'expected_version': 2, 'notification_id': n['id'], 'expected_notification_version': n['version'], 'actor': '合成操作人', 'note': '模拟送达', 'checked': True, 'scenario': 'delivered'})
                n = detail()['notifications'][0]
                run('record_feedback', {'expected_version': 2, 'notification_id': n['id'], 'expected_notification_version': n['version'], 'recipient_id': n['snapshot']['draft']['recipient']['id'], 'received_at': instant, 'reporter': '合成联络人', 'method': 'demo_worklog', 'source': 'DEMO28-收到引用', 'content': '合成已收到，仅留本地记录', 'actor': '合成登记人', 'checked': True})
            run('create_tracking', {'expected_version': 2, 'actor': '合成值班人', 'responsible': '合成巡护岗', 'reason': '合成后续跟踪', 'next_review_at': deadline, 'checked': True, 'area_id': c.AREA['id'], 'area_version': c.AREA['record_version'], 'notification_ids': [n['id'] for n in detail()['notifications']]})
            if kind != 'missing_field':
                run('record_field_review', {'expected_version': 2, 'expected_tracking_version': detail()['tracking']['version'], 'actor': '合成登记人', 'responsible': '合成巡护岗', 'next_review_at': deadline, 'checked': True, 'reason': '有来源的合成结束意见', 'started_at': instant, 'ended_at': instant, 'reviewer': '合成现场人', 'source': 'DEMO28-现场引用', 'method': '合成巡护', 'coverage': 'complete', 'coverage_note': '演示村全部范围的人工声明', 'uncovered_note': '', 'personnel_threat': 'no_current_threat_reported', 'conclusion': '未发现当前危险报告', 'record': '合成现场记录，不代表实际到场', 'disposition': 'recommend_end', 'missing_information': ''})
                t = detail()['tracking'];cl = t['closure']
                common = {'expected_version': 2, 'expected_tracking_version': t['version'], 'expected_closure_version': cl['version'], 'actor': '合成提交人', 'reason': '合成结束理由'}
                run('submit_tracking_closure', common | {'expected_basis': cl['basis_digest'], 'responsible': '合成后续观察岗', 'confirm_by': confirm_by, 'checked_signals': True, 'unresolved': [{'notification_id': n['id'], 'reason': '继续核对模拟通知', 'responsible': '合成联络岗'} for n in cl['unresolved_notifications']]})
                if kind in ('closed', 'reopened'):
                    t = detail()['tracking'];cl = t['closure']
                    run('confirm_tracking_closure', {'expected_version': 2, 'expected_tracking_version': t['version'], 'expected_closure_version': cl['version'], 'actor': '合成确认人', 'reason': '重新核对完成', 'expected_basis': cl['basis_digest'], 'checked_evidence': True, 'checked_unresolved': True})
                if kind == 'reopened':
                    t = detail()['tracking'];cl = t['closure']
                    run('reopen_tracking', {'expected_version': 2, 'expected_tracking_version': t['version'], 'expected_closure_version': cl['version'], 'actor': '合成重开人', 'reason': '出现合成后续线索', 'source': 'DEMO28-重开引用', 'responsible': '合成新巡护岗', 'next_review_at': deadline})
            labels = {'missing_field': '已有模拟通知，缺现场复核', 'pending': '待确认，未完成通知有责任', 'closed': '已结束，保留模拟送达与收到', 'reopened': '有据重开，需要新现场复核'}
            scenarios.append({'kind': kind, 'public_id': public_id, 'label': labels[kind], 'state_at_creation': detail()['tracking']['status']})
    manifest = {'pack_version': 'conflict-demo-v1', 'synthetic': True, 'created_at': current.isoformat(),
                'confirm_by': confirm_by, 'review_deadline': deadline, 'database': str(db), 'scenarios': scenarios,
                'model_connected': False, 'real_notification_sent': False, 'trace_file': 'trace.json'}
    (folder / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    (folder / 'trace.json').write_text(json.dumps(traces, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Create a new isolated synthetic conflict pack; no external actions')
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--port', type=int, default=8798)
    args = parser.parse_args()
    pack = create_pack()
    print(json.dumps(pack, ensure_ascii=False, indent=2), flush=True)
    if args.serve:
        from conflict_server import make_server
        service = make_server(Path(pack['database']), args.port)
        print(f'Independent synthetic demo: http://127.0.0.1:{service.server_port}', flush=True)
        try:
            service.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            service.server_close()
