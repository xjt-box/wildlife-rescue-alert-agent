"""Generate and verify dedicated synthetic fixtures. No provider, credentials or networking."""
import argparse
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path

from storage import ApiError, FACT_FIELDS, connect, now

SANDBOX_ROOT = Path(__file__).resolve().parent / 'data' / 'sandboxes'
PACK_VERSION = 'rescue-synthetic-v1'


def database_digest(con):
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='synthetic_manifest' ORDER BY name")]
    content = []
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        content.append([table, [tuple(row) for row in con.execute('SELECT * FROM ' + quoted + ' ORDER BY rowid')]])
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def validate_sandbox(db, *, root=None):
    root = SANDBOX_ROOT if root is None else root
    db = Path(db).resolve()
    try:
        db.relative_to(Path(root).resolve())
    except ValueError:
        raise ApiError(403, 'SYNTHETIC_SCOPE_REQUIRED', '只接受专用合成验证目录中的生成库，不能使用日常库。')
    if not db.is_file():
        raise ApiError(422, 'SYNTHETIC_INVALID', '找不到完整的合成验证库。')
    try:
        con = sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)
        try:
            con.execute('PRAGMA query_only=ON')
            con.execute('BEGIN')
            row = con.execute('SELECT payload_json FROM synthetic_manifest WHERE id=1').fetchone()
            manifest = json.loads(row[0]) if row else {}
            if (manifest.get('pack_version') != PACK_VERSION or manifest.get('data_scope') != 'generated_synthetic'
                    or len(manifest.get('scenarios', [])) != 8 or manifest.get('database_sha256') != database_digest(con)):
                raise ValueError('invalid manifest')
            return manifest
        finally:
            con.close()
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        raise ApiError(422, 'SYNTHETIC_INVALID', '合成验证库缺少有效生成记录、内容已改变或文件损坏，请重新生成。')


def create_sandbox(*, root=None, scenario_pack='standard'):
    from server import initialize, save_event, save_review
    from operations import create_task, apply_action
    from handovers import create_handover, apply_handover_action
    if scenario_pack not in {'standard', 'closures'}:
        raise ValueError('Unknown synthetic scenario pack')
    root = Path(SANDBOX_ROOT if root is None else root)
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='synthetic-', dir=root))
    db = directory / 'rescue.sqlite3'
    initialize(db)
    labels = ['尚未核实', '任务草稿', '已接单未到场', '现场完成未交接', '交接待确认', '交接已确认', '交接已作废', '任务依据过时']
    events, facts = {}, {}
    for number, label in enumerate(labels, 1):
        key = f'synthetic-seed-{number:02d}'
        event = save_event(db, {'description': '合成场景：' + label, 'location_label': '合成东门巡护点'}, key, key)[0]
        events[number] = event['public_id']
        facts[number] = dict(location_label='合成东门巡护点', observed_at=now(), animal_description='合成疑似受伤鸟类', quantity=1, personnel_risk='no_injury_reported')
        if number > 1:
            save_review(db, event['public_id'], {'expected_version': 1, 'facts': facts[number],
                        'verified_fields': list(FACT_FIELDS), 'source': '合成资料生成器', 'reason': '固定练习场景'}, key+'-review', key)

    def task(number, actions):
        key = f'synthetic-task-{number:02d}'
        result = create_task(db, events[number], {'team_id': 'DEMO-T01', 'category': 'birds',
                             'content': '合成现场核查任务', 'expected_event_version': 2}, key, key)[0]
        for version, action in enumerate(actions, 1):
            result = apply_action(db, result['public_id'], {'action': action, 'expected_task_version': version,
                                  'expected_event_version': 2, 'source': '合成队伍回报', 'note': '固定合成动作',
                                  'happened_at': now(), 'verified': True}, key+'-'+action, key)[0]
        return result

    second_task = task(2, [] if scenario_pack == 'standard' else ['confirm', 'accept', 'arrive', 'complete'])
    completed = {2: second_task}
    for number in range(4, 8):
        result = task(number, ['confirm', 'accept', 'arrive', 'complete'])
        completed[number] = result
        if number == 4:
            continue
        key = f'synthetic-handover-{number:02d}'
        handover = create_handover(db, result['public_id'], {'expected_event_version': 2, 'expected_task_version': 5,
                                   'fields': {'institution_id': 'DEMO-I01', 'animal_description': '合成疑似受伤鸟类',
                                              'quantity': 1, 'received_at': now(), 'sender': '合成交接方',
                                              'receiver': '合成接收方', 'evidence_ref': '合成回执编号'},
                                   'source': '合成双方回报', 'note': '固定合成整批交接'}, key, key)[0]
        if number >= 6:
            for version, action in enumerate(['confirm'] if number == 6 else ['confirm', 'void'], 1):
                handover = apply_handover_action(db, handover['public_id'], {'action': action, 'expected_handover_version': version,
                                                 'expected_event_version': 2, 'expected_task_version': 5,
                                                 'source': '合成资料生成器', 'note': '固定合成核对或作废动作',
                                                 'object_verified': True, 'receipt_verified': True}, key+'-'+action, key)[0]
    task(8, [])
    save_review(db, events[8], {'expected_version': 2, 'facts': facts[8] | {'location_label': '合成更正西门', 'personnel_risk': 'possible_danger'},
                'verified_fields': list(FACT_FIELDS), 'source': '合成地点更正', 'reason': '演示旧任务依据过时'}, 'synthetic-stale-review', 'synthetic-stale')
    if scenario_pack == 'closures':
        from closures import submit_closure, apply_closure_action
        for number, branch, actions, label in [
            (2, 'no_rescue_needed', ['withdraw'], '结案审阅已撤回'),
            (4, 'not_found', [], '结案审阅待确认'),
            (6, 'transferred', ['confirm'], '移交后已协调结案'),
            (7, 'not_found', ['confirm', 'reopen'], '结案后已重新处理'),
        ]:
            key = f'synthetic-closure-{number:02d}'
            fields = {'branch': branch, 'task_id': completed[number]['public_id'],
                      'finding': {'no_rescue_needed': '合成专业意见：无需救护', 'not_found': '合成现场巡查未找到动物',
                                  'transferred': '合成整批移交记录已核对'}[branch],
                      'evidence_ref': '合成结案材料引用-' + str(number),
                      'followup': '合成责任方继续跟进；不代表动物康复', 'responsible': '合成后续责任方'}
            result = submit_closure(db, events[number], {'expected_event_version': 2, 'fields': fields,
                                    'source': '合成现场回报核对', 'note': '生成专用结案练习场景'}, key, key)[0]
            for version, action in enumerate(actions, 1):
                result = apply_closure_action(db, result['public_id'], {
                    'action': action, 'expected_closure_version': version, 'expected_event_version': 2,
                    'source': '合成结论及责任核对',
                    'note': '合成材料需补核，重新处理' if action == 'reopen' else '合成人工审阅动作',
                    'outcome_verified': True, 'followup_verified': True}, key+'-'+action, key)[0]
            labels[number - 1] = label
    # Accepted task reserves the shared team, so it is generated after all completed tasks.
    task(3, ['confirm', 'accept'])
    with connect(db) as con:
        manifest = {'pack_version': PACK_VERSION, 'data_scope': 'generated_synthetic', 'created_at': now(),
                    'scenarios': [{'id': f'S{n:02d}', 'event_id': events[n], 'label': label} for n, label in enumerate(labels, 1)],
                    'database_sha256': database_digest(con)}
        con.execute('CREATE TABLE synthetic_manifest(id INTEGER PRIMARY KEY CHECK(id=1),payload_json TEXT NOT NULL)')
        con.execute('INSERT INTO synthetic_manifest VALUES(1,?)', (json.dumps(manifest, ensure_ascii=False),))
    validate_sandbox(db, root=root)
    return db


def export_bundle(db):
    from assistant import projection, CONTEXT_VERSION
    manifest = validate_sandbox(db)
    snapshots = [projection(db, item['event_id']) for item in manifest['scenarios']]
    if validate_sandbox(db) != manifest:
        raise ApiError(409, 'SYNTHETIC_CHANGED', '生成资料在读取期间发生变化，请重新生成。')
    return {'data_scope': 'verified_generated_synthetic', 'pack_version': PACK_VERSION,
            'context_version': CONTEXT_VERSION, 'database_sha256': manifest['database_sha256'],
            'scenarios': [{**item, 'snapshot': value} for item, value in zip(manifest['scenarios'], snapshots)],
            'model_connected': False, 'export_destination': 'local_stdout_only'}


def main():
    parser = argparse.ArgumentParser(description='Local synthetic validation fixtures; no model requests')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('create')
    for name in ('serve', 'export'):
        item = sub.add_parser(name)
        item.add_argument('--db', type=Path, required=True)
        if name == 'serve':
            item.add_argument('--port', type=int, default=8792)
    args = parser.parse_args()
    try:
        if args.action == 'create':
            print(str(create_sandbox()), flush=True)
        elif args.action == 'export':
            print(json.dumps(export_bundle(args.db), ensure_ascii=False, indent=2))
        else:
            from server import make_server
            server = make_server(args.db.resolve(), args.port, synthetic_readonly=True)
            print(f'Synthetic read-only: http://127.0.0.1:{server.server_port}', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
    except ApiError as exc:
        parser.exit(2, exc.code + ': ' + exc.message + '\n')


if __name__ == '__main__':
    main()
