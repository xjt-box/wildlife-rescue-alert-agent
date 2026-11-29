"""Bound read-only conflict tools for dedicated generated offline fixtures. No network."""
import argparse
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import conflict as c
import reminders
from storage import ApiError

VERSION = 'conflict-readonly-tools-v1'
FIXTURE_ROOT = Path(__file__).resolve().parent / 'data/conflict-tool-fixtures'
TOOLS = {
    'get_conflict_progress': 'stage_statuses',
    'get_conflict_closure_readiness': 'closure_readiness',
    'get_conflict_evidence': 'evidence_records',
}
STATES = {
    'review': {'reviewed', 'unverified'}, 'evaluate': set(c.OUTCOMES) | {'missing'},
    'reminder': {'draft', 'reviewed'}, 'notify': {'ready', 'delivered', 'failed', 'unknown'},
    'feedback': {'void', 'recorded'}, 'field': {'missing', 'recorded'},
    'closure': {'tracking', 'pending', 'closed'},
}
TOOL_SCHEMAS = [{'name': name, 'parameters': {
    'type': 'object', 'properties': {}, 'additionalProperties': False}} for name in TOOLS]
TABLES = {
    'conflict_observations', 'conflict_reviews', 'conflict_evaluations', 'conflict_receipts',
    'conflict_drafts', 'conflict_draft_history', 'conflict_notifications',
    'conflict_notification_attempts', 'conflict_received_feedback', 'conflict_tracking',
    'conflict_field_reviews', 'conflict_tracking_actions',
}
# Business reasons are mapped exactly, never forwarded as arbitrary source text.
BLOCKERS = {
    '当前观测人员危险未明确核实为无当前报告。': 'THREAT_NOT_VERIFIED',
    '尚无现场复核。': 'FIELD_REVIEW_MISSING',
    '最新复核需建议结束、完整覆盖、无当前危险报告且无资料缺口。': 'FIELD_REVIEW_INCOMPLETE',
    '复核后的观测、区域或规则已变化，请重新现场复核。': 'FIELD_BASIS_CHANGED',
    '现场复核早于最新观测。': 'REVIEW_BEFORE_OBSERVATION',
    '最新观察时间不明确。': 'OBSERVATION_TIME_UNKNOWN',
    '存在晚于本次复核的危险记录，请补充复核。': 'LATER_DANGER',
    '已到下次复核期限，请重新复核。': 'REVIEW_DEADLINE_EXPIRED',
    '重新打开后需补充新的现场复核。': 'NEW_REVIEW_AFTER_REOPEN_REQUIRED',
}


@contextmanager
def readonly(db):
    con = sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON')
        con.execute('BEGIN')
        yield con
    finally:
        con.close()


def database_digest(con):
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if names != TABLES:
        c.fail('SYNTHETIC_INVALID', '专用合成资料表集不完整。', 403)
    # Only constant allowlisted table names enter SQL.
    return c.digest([[name, [tuple(r) for r in con.execute(
        'SELECT * FROM "' + name + '" ORDER BY rowid')]] for name in sorted(TABLES)])


def create_fixture(root=FIXTURE_ROOT):
    from conflict_demo import create_pack
    pack = create_pack(root)
    db = Path(pack['database'])
    with readonly(db) as con:
        checksum = database_digest(con)
    marker = {'version': VERSION, 'database_digest': checksum,
              'object_ids': [s['public_id'] for s in pack['scenarios']]}
    (db.parent / 'tools-manifest.json').write_text(json.dumps(marker, indent=2), encoding='utf-8')
    return pack


def checked_detail(db, root, object_id):
    db, root = Path(db).resolve(), Path(root).resolve()
    try:
        db.relative_to(root)
        if db.name != 'conflict.sqlite3' or not db.is_file():
            raise ValueError('path')
        marker = json.loads((db.parent / 'tools-manifest.json').read_text(encoding='utf-8'))
        if set(marker) != {'version', 'database_digest', 'object_ids'} or marker['version'] != VERSION:
            raise ValueError('marker')
        with readonly(db) as con:
            checksum = database_digest(con)
            ids = [r[0] for r in con.execute('SELECT public_id FROM conflict_observations ORDER BY id')]
            if len(ids) != 4 or marker['object_ids'] != ids or marker['database_digest'] != checksum:
                raise ValueError('integrity')
            if object_id not in ids:
                c.fail('SCOPE_MISMATCH', '请通过选择器选择本合成资料集中的观测。', 403)
            value = c.detail(con, object_id)
        basis = c.digest({'database': checksum, 'area': c.AREA, 'rule': c.RULE,
                          'recipient': reminders.RECIPIENT, 'template': reminders.TEMPLATE})
        return value, basis
    except ApiError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        c.fail('SYNTHETIC_INVALID', '专用合成资料校验失败，请重新生成；未读取日常库。', 403)


def deadlines(d):
    t = d['tracking']
    cl = t['closure'] if t else None
    latest = cl['history'][0] if cl and cl['history'] else None
    confirm = latest['payload']['confirm_by'] if latest and latest['action'] == 'submit' else None
    review = t['next_review_at'] if t else None
    observed = d['facts'].get('observed_at')
    valid_until = (c.timestamp(observed) + timedelta(minutes=30)).isoformat() if observed else None
    instant = c.now()
    expired = lambda value: bool(value and c.timestamp(instant) >= c.timestamp(value))
    return {'confirm_by': confirm, 'next_review_at': review, 'checked_at': instant,
            'confirm_expired': expired(confirm), 'review_expired': expired(review),
            'observation_valid_until': valid_until,
            'observation_expired': bool(valid_until and c.timestamp(instant) > c.timestamp(valid_until)),
            'expired': expired(confirm) or expired(review)}


def time_guard(d):
    return {k: v for k, v in deadlines(d).items() if k != 'checked_at'}


@dataclass(frozen=True)
class Scope:
    database: Path
    root: Path
    object_id: str
    request_id: str
    basis: str
    time_basis: str


def bind_scope(db, object_id, request_id, root=FIXTURE_ROOT):
    if not isinstance(object_id, str) or not re.fullmatch(r'O\d{6,}', object_id):
        c.fail('SCOPE_REQUIRED', '请先选择预警观测。', 403)
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', request_id):
        c.fail('REQUEST_ID_INVALID', '宿主请求编号无效。')
    d, basis = checked_detail(db, root, object_id)
    return Scope(Path(db).resolve(), Path(root).resolve(), object_id, request_id,
                 basis, c.digest(time_guard(d)))


def validate_current(scope):
    d, basis = checked_detail(scope.database, scope.root, scope.object_id)
    if basis != scope.basis:
        c.fail('CONTEXT_STALE', '资料或配置已变化，请重新读取。', 409)
    if c.digest(time_guard(d)) != scope.time_basis:
        c.fail('DEADLINE_EXPIRED', '请求期间跨过资料期限，请重新读取。', 409)
    return d


def project(d):
    """Construct an allowlist projection; never copy source payloads into results."""
    records, stages = [], []

    def record(kind, rid, version, at, stage, related=()):
        key = kind + ':' + str(rid)
        records.append({'record_kind': kind, 'record_id': key, 'version': version,
                        'recorded_at': at, 'related_record_ids': list(related), 'local_stage': stage})
        return key

    def stage(name, state, ids, stale=False):
        if state not in STATES[name]:
            c.fail('PROJECTION_INVALID', '资料状态不在只读白名单内。', 422)
        stages.append({'stage': name, 'state': state, 'record_ids': ids, 'stale': bool(stale)})

    obs = record('observation', d['public_id'], d['record_version'], d['recorded_at'], 'review')
    review_ids = [record('fact_review', r['id'], r['record_version'], r['recorded_at'], 'review', [obs])
                  for r in d['reviews']]
    stage('review', 'reviewed' if review_ids else 'unverified', [obs] + review_ids)
    ev_ids = [record('evaluation', e['id'], e['record_version'], e['result']['evaluated_at'], 'evaluate', [obs])
              for e in d['evaluations']]
    stage('evaluate', d['evaluations'][0]['result']['outcome'] if ev_ids else 'missing', ev_ids,
          bool(ev_ids and (d['evaluations'][0]['basis_stale'] or d['evaluations'][0]['time_stale'])))
    for draft in d['reminders']:
        key = record('draft', draft['id'], draft['version'], draft['snapshot']['recorded_at'], 'reminder', [obs])
        stage('reminder', draft['snapshot']['status'], [key], draft['basis_stale'] or draft['time_stale'])
    for n in d['notifications']:
        key = record('notification', n['id'], n['version'], n['snapshot']['confirmed_at'], 'notify', [obs])
        stage('notify', n['status'], [key], n['basis_stale'] or n['time_stale'])
        for f in n['received_feedback']:
            fk = record('feedback', f['id'], n['version'], f['recorded_at'], 'feedback', [key])
            stage('feedback', 'void' if f['void'] else 'recorded', [fk])
    t = d['tracking']
    cl = t['closure'] if t else None
    field = t['reviews'][0]['payload'] if t and t['reviews'] else None
    if t:
        tk = record('tracking', t['id'], t['version'], t['created_at'], 'field', [obs])
        field_ids = []
        for r in t['reviews']:
            field_ids.append(record('field_review', r['id'], r['version'], r['recorded_at'], 'field', [tk]))
        stage('field', 'recorded' if field_ids else 'missing', [tk] + field_ids[:1], t['overdue'] or t['area_stale'])
        closure_ids = []
        for h in cl['history']:
            hk = record('closure_action', h['id'], h['version'], h['recorded_at'], 'closure', [tk])
            closure_ids.append(hk)
        stage('closure', cl['state'], closure_ids[:1] or [tk], bool(cl['changed_fields']) or cl['expired'])
    if field and field['disposition'] not in {'continue_tracking', 'needs_information', 'recommend_end'}:
        c.fail('PROJECTION_INVALID', '复核建议不在只读白名单内。', 422)
    codes = [BLOCKERS.get(reason, 'UNMAPPED_BUSINESS_BLOCKER') for reason in cl['blockers']] if cl else ['TRACKING_MISSING']
    if cl and cl['expired']:
        codes.append('CONFIRM_DEADLINE_EXPIRED')
    if cl and cl['changed_fields']:
        codes.append('CLOSURE_BASIS_CHANGED')
    unresolved = cl['unresolved_notifications'] if cl else [n for n in d['notifications']
                    if n['status'] != 'delivered' or not n['received_confirmed']]
    proposal = None
    if cl and cl['history']:
        latest = cl['history'][0]
        proposal = latest['payload'] if latest['action'] == 'submit' else latest['payload'].get('proposal')
    plans = {p['notification_id']: p for p in proposal.get('unresolved', [])} if proposal else {}
    responsible = all(n['id'] in plans and bool(plans[n['id']]['responsible'].strip()) for n in unresolved)
    allowed_changed = {'observation_version', 'facts', 'area', 'rule', 'tracking_version',
                       'responsible', 'next_review_at', 'field', 'latest_danger_at', 'drafts', 'notifications'}
    return {
        'stage_statuses': stages, 'deadlines': deadlines(d),
        'closure_readiness': {
            'tracking_state': cl['state'] if cl else 'missing', 'blocker_codes': sorted(set(codes)),
            'changed_fields': [k if k in allowed_changed else 'unknown' for k in cl['changed_fields']] if cl else [],
            'coverage': {'complete': 'full', 'partial': 'partial', 'unknown': 'unknown'}.get(field['coverage'], 'unknown') if field else 'unknown',
            'review_conclusion': field['disposition'] if field else None,
            'latest_danger_time': cl['basis']['latest_danger_at'] if cl else None,
            'basis_stale': bool(cl and cl['changed_fields']),
        },
        'evidence_records': records,
        'responsibility_summary': {'unresolved_notification_count': len(unresolved),
                                   'responsibility_recorded': responsible if unresolved else None},
    }


def invoke_tool(scope, name, arguments, tool_result_id):
    if not isinstance(name, str) or name not in TOOLS or type(arguments) is not dict or arguments:
        c.fail('TOOL_REJECTED', '工具或参数超出当前只读范围。', 403)
    if not isinstance(tool_result_id, str) or not re.fullmatch(r'T[1-9]\d*', tool_result_id):
        c.fail('TOOL_REJECTED', '宿主工具结果编号无效。')
    d = validate_current(scope)
    p = project(d)
    fields = [TOOLS[name]] + (['responsibility_summary'] if name == 'get_conflict_evidence' else ['deadlines'])
    data = {key: p[key] for key in fields}
    citations = []
    for i, r in enumerate(p['evidence_records']):
        citations.append({'request_id': scope.request_id, 'domain': 'conflict', 'object_id': scope.object_id,
                          'tool_result_id': tool_result_id, 'citation_id': 'R' + str(i + 1),
                          'record_kind': r['record_kind'], 'record_id': r['record_id'],
                          'record_version': r['version'], 'recorded_at': r['recorded_at'],
                          'field_paths': fields, 'local_stage': r['local_stage']})
    result = {'request_id': scope.request_id, 'tool_result_id': tool_result_id, 'domain': 'conflict',
              'object_id': scope.object_id, 'environment': 'generated_offline_fixture', 'basis': scope.basis,
              'source_versions': [{'kind': r['record_kind'], 'id': r['record_id'], 'version': r['version']}
                                  for r in p['evidence_records']],
              'generated_at': c.now(), 'data': data, 'citations': citations, 'untrusted_data': True,
              'external_allowed': False, 'model_connected': False, 'tool_version': VERSION}
    # A second transaction catches edits made while building the projection.
    validate_current(scope)
    return result


def demo(root=FIXTURE_ROOT):
    pack = create_fixture(root)
    db = Path(pack['database'])
    with readonly(db) as con:
        before = database_digest(con)
    results, trace = [], []
    for scene in pack['scenarios']:
        scope = bind_scope(db, scene['public_id'], 'TOOLS30_' + scene['kind'], root)
        for index, name in enumerate(TOOLS, 1):
            result = invoke_tool(scope, name, {}, 'T' + str(index))
            results.append(result)
            trace.append({'request_id': scope.request_id, 'object_id': scope.object_id, 'tool': name,
                          'arguments': {}, 'result_sha256': c.digest(result), 'basis': scope.basis})
    with readonly(db) as con:
        after = database_digest(con)
    return {'version': VERSION, 'database': str(db), 'fixture_created': True,
            'query_rows_unchanged': before == after, 'before_digest': before, 'after_digest': after,
            'model_requests': 0, 'results': results, 'trace': trace}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Generate isolated fixtures and run 12 offline tool reads')
    parser.add_argument('command', choices=['demo'])
    parser.parse_args()
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
