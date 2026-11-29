"""Host-bound read-only tools for generated rescue fixtures; no model or HTTP client."""
import argparse
import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import sandbox
import closures as coordination
from assistant import fingerprint
from storage import ApiError, FACT_FIELDS, now

VERSION = 'rescue-readonly-tools-v1'
PROJECTION_VERSION = 'rescue-projection-v2'
FIXTURE_ROOT = Path(__file__).resolve().parent / 'data/rescue-tool-fixtures'
TABLES = {'events', 'reports', 'audit_entries', 'intake_adoptions', 'fact_reviews', 'demo_resources', 'tasks',
          'task_actions', 'handovers', 'handover_actions', 'closures', 'closure_actions',
          'sqlite_sequence', 'synthetic_manifest'}
TOOLS = {'get_event_facts': 'fact_summary', 'get_rescue_progress': 'tasks',
         'get_handover_destination': 'handovers'}
TOOL_SCHEMAS = [{'name': name, 'parameters': {'type': 'object', 'properties': {},
                 'additionalProperties': False}} for name in TOOLS]
TASK_STATES = {'draft', 'pending_acceptance', 'accepted', 'on_site', 'completed',
               'rejected', 'cancelled', 'cancellation_pending'}
HANDOVER_STATES = {'pending', 'confirmed', 'voided'}
CLOSURE_STATES = {'pending', 'confirmed', 'withdrawn', 'reopened'}
ALIASES = {'DEMO-I01': '合成接收机构甲', 'DEMO-I02': '合成接收机构乙'}
STAGES = {'event': 'review', 'fact_review': 'review', 'task': 'progress',
          'task_action': 'progress', 'handover': 'handover', 'closure': 'closure'}


def fail(code, message='救护只读资料校验未完成，请重新生成或人工查阅。', status=403):
    raise ApiError(status, code, message)


def strict_json(value):
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = item
        return result
    return json.loads(value, object_pairs_hook=unique)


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
        fail('SYNTHETIC_INVALID')
    return sandbox.database_digest(con)


def schema_digest(con):
    rows = [tuple(r) for r in con.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name")]
    return fingerprint(rows)


def create_fixture(root=FIXTURE_ROOT, *, scenario_pack='standard'):
    db = sandbox.create_sandbox(root=root, scenario_pack=scenario_pack)
    with readonly(db) as con:
        manifest = strict_json(con.execute('SELECT payload_json FROM synthetic_manifest WHERE id=1').fetchone()[0])
        marker = {'version': VERSION, 'database_digest': database_digest(con),
                  'schema_digest': schema_digest(con), 'manifest_digest': fingerprint(manifest),
                  'object_ids': [s['event_id'] for s in manifest['scenarios']], 'aliases': ALIASES}
    (db.parent / 'tools-manifest.json').write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'database': str(db), 'scenarios': manifest['scenarios'], 'tool_version': VERSION}


def positive(value):
    if type(value) is not int or value < 1:
        fail('SYNTHETIC_INVALID')
    return value


def stamp(value):
    if value is not None:
        if not isinstance(value, str) or datetime.fromisoformat(value).tzinfo is None:
            fail('SYNTHETIC_INVALID')
    return value


def enum(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        fail('SYNTHETIC_INVALID')
    return value


def public_id(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(prefix + r'\d{6,}', value):
        fail('SYNTHETIC_INVALID')
    return value


def project(con, event, aliases):
    """Construct typed allowlist values and source-specific citation metadata."""
    records = []

    def record(kind, row, fields, version=None):
        rid = kind + ':' + str(positive(row['id']))
        records.append({'record_kind': kind, 'record_id': rid,
                        'record_version': positive(version if version is not None else row['record_version']),
                        'recorded_at': stamp(row['recorded_at'] if kind == 'task_action' else row['created_at']),
                        'field_paths': fields, 'local_stage': STAGES[kind]})
        return rid

    positive(event['record_version'])
    event_ref = record('event', event, ['event_version', 'fact_summary', 'tasks', 'handovers', 'closures', 'coordination_summary'])
    latest = con.execute('SELECT * FROM fact_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1', (event['id'],)).fetchone()
    facts = strict_json(latest['facts_json']) if latest else {k: event[k] for k in FACT_FIELDS}
    verified = strict_json(latest['verified_json']) if latest else []
    if (type(facts) is not dict or set(facts) != set(FACT_FIELDS) or type(verified) is not list
            or any(type(k) is not str or k not in FACT_FIELDS for k in verified) or len(verified) != len(set(verified))):
        fail('SYNTHETIC_INVALID')
    for key in ('location_label', 'animal_description'):
        if facts[key] is not None and type(facts[key]) is not str:
            fail('SYNTHETIC_INVALID')
    if facts['quantity'] is not None:
        positive(facts['quantity'])
    summary = {'verified_fields': [k for k in FACT_FIELDS if k in verified],
               'missing_fields': [k for k in FACT_FIELDS if k not in verified or facts[k] in (None, '', 'unknown')],
               'location_present': bool(facts['location_label']), 'animal_description_present': bool(facts['animal_description']),
               'quantity': facts['quantity'], 'quantity_verified': 'quantity' in verified and facts['quantity'] is not None,
               'personnel_risk': enum(facts['personnel_risk'], {'unknown', 'no_injury_reported', 'possible_danger'}),
               'observed_at': stamp(facts['observed_at']), 'latest_review_recorded_at': stamp(latest['created_at']) if latest else None}
    if latest:
        record('fact_review', latest, ['fact_summary'])
    tasks, task_rows = [], {}
    for row in con.execute('SELECT * FROM tasks WHERE event_id=? ORDER BY id', (event['id'],)):
        task_rows[row['id']] = row
        action = con.execute('SELECT * FROM task_actions WHERE task_id=? ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone()
        tasks.append({'record_id': record('task', row, ['tasks']), 'task_id': public_id(row['public_id'], 'T'),
                      'status': enum(row['status'], TASK_STATES), 'version': positive(row['record_version']),
                      'based_event_version': positive(row['based_event_version']),
                      'facts_stale': row['based_event_version'] != event['record_version'],
                      'last_happened_at': stamp(row['last_happened_at']),
                      'last_action_recorded_at': stamp(action['recorded_at']) if action else None})
        if action:
            record('task_action', action, ['tasks'], version=1)
    handovers = []
    for row in con.execute('SELECT * FROM handovers WHERE event_id=? ORDER BY id', (event['id'],)):
        task = task_rows.get(row['task_id'])
        if task is None:
            fail('SYNTHETIC_INVALID')
        fields = strict_json(row['fields_json'])
        institution = fields['institution_id']
        if institution and institution not in aliases:
            fail('SYNTHETIC_INVALID')
        quantity = fields['quantity']
        if quantity is not None:
            positive(quantity)
        handovers.append({'record_id': record('handover', row, ['handovers']),
                          'handover_id': public_id(row['public_id'], 'H'), 'task_id': public_id(task['public_id'], 'T'),
                          'status': enum(row['status'], HANDOVER_STATES), 'version': positive(row['record_version']),
                          'based_event_version': positive(row['based_event_version']), 'based_task_version': positive(row['based_task_version']),
                          'facts_stale': row['based_event_version'] != event['record_version'],
                          'task_basis_stale': row['based_task_version'] != task['record_version'],
                          'institution_alias': aliases[institution] if institution else None, 'quantity': quantity,
                          'received_at': stamp(fields['received_at']), 'confirmed_at': stamp(row['confirmed_at'])})
    closures = []
    closure_basis = None
    for row in con.execute('SELECT * FROM closures WHERE event_id=? ORDER BY id', (event['id'],)):
        fields = strict_json(row['fields_json'])
        if (type(fields) is not dict or set(fields) != coordination.FIELDS
                or any(type(v) is not str for v in fields.values())):
            fail('SYNTHETIC_INVALID')
        branch = enum(fields['branch'], set(coordination.BRANCHES))
        task_id = public_id(fields['task_id'], 'T')
        if not any(t['task_id'] == task_id for t in tasks):
            fail('SYNTHETIC_INVALID')
        action = con.execute('SELECT action,recorded_at FROM closure_actions WHERE closure_id=? ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone()
        status = enum(row['status'], CLOSURE_STATES)
        if action is None or action['action'] != {'pending':'submit', 'confirmed':'confirm', 'withdrawn':'withdraw', 'reopened':'reopen'}[status]:
            fail('SYNTHETIC_INVALID')
        if closure_basis is None:
            closure_basis = coordination.basis_hash(coordination.basis(con, event))
        closures.append({'record_id': record('closure', row, ['closures', 'coordination_summary']),
                         'closure_id': public_id(row['public_id'], 'C'), 'status': enum(row['status'], CLOSURE_STATES),
                         'version': positive(row['record_version']), 'confirmed_at': stamp(row['confirmed_at']),
                         'branch': branch, 'task_id': task_id, 'basis_stale': row['basis_hash'] != closure_basis,
                         'last_action': action['action'], 'last_action_recorded_at': stamp(action['recorded_at'])})
    active = [c for c in closures if c['status'] in {'pending', 'confirmed'}]
    if len(active) > 1:
        fail('SYNTHETIC_INVALID')
    current = active[0] if active else None
    current_summary = {'status': ('closed' if current['status'] == 'confirmed' else 'pending_review') if current else 'open',
                       'current_record_id': current['record_id'] if current else None,
                       'latest_record_id': closures[-1]['record_id'] if closures else None,
                       'record_count': len(closures), 'current_basis_stale': current['basis_stale'] if current else None}
    return {'event_version': event['record_version'], 'fact_summary': summary, 'tasks': tasks,
            'handovers': handovers, 'closures': closures, 'coordination_summary': current_summary}, records


def checked_snapshot(db, root, object_id):
    db, root = Path(db).resolve(), Path(root).resolve()
    try:
        db.relative_to(root)
        if db.parent == root or db.name != 'rescue.sqlite3' or not db.is_file():
            raise ValueError('path')
        marker = strict_json((db.parent / 'tools-manifest.json').read_text(encoding='utf-8'))
        if (type(marker) is not dict or set(marker) != {'version', 'database_digest', 'schema_digest', 'manifest_digest', 'object_ids', 'aliases'}
                or marker['version'] != VERSION or marker['aliases'] != ALIASES):
            raise ValueError('marker')
        if type(marker['object_ids']) is not list or object_id not in marker['object_ids']:
            fail('SCOPE_MISMATCH')
        with readonly(db) as con:
            digest = database_digest(con)
            if digest != marker['database_digest'] or schema_digest(con) != marker['schema_digest']:
                raise ValueError('integrity')
            manifests = con.execute('SELECT id,payload_json FROM synthetic_manifest').fetchall()
            if len(manifests) != 1 or manifests[0]['id'] != 1:
                raise ValueError('manifest rows')
            manifest = strict_json(manifests[0]['payload_json'])
            if (set(manifest) != {'pack_version', 'data_scope', 'created_at', 'scenarios', 'database_sha256'}
                    or manifest['pack_version'] != sandbox.PACK_VERSION or manifest['data_scope'] != 'generated_synthetic'
                    or manifest['database_sha256'] != digest or fingerprint(manifest) != marker['manifest_digest']):
                raise ValueError('manifest')
            scenes = manifest['scenarios']
            if (type(scenes) is not list or len(scenes) != 8
                    or any(set(s) != {'id', 'event_id', 'label'} for s in scenes)
                    or [s['id'] for s in scenes] != [f'S{i:02}' for i in range(1, 9)]):
                raise ValueError('scenes')
            ids = [public_id(r[0], 'E') for r in con.execute('SELECT public_id FROM events ORDER BY id')]
            if len(ids) != 8 or marker['object_ids'] != ids or [s['event_id'] for s in scenes] != ids:
                raise ValueError('objects')
            event = con.execute('SELECT * FROM events WHERE public_id=?', (object_id,)).fetchone()
            data, refs = project(con, event, marker['aliases'])
        basis = fingerprint({'marker': marker, 'version': VERSION, 'pack_version': sandbox.PACK_VERSION,
                             'projection_version': PROJECTION_VERSION})
        return data, refs, basis
    except ApiError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, IndexError):
        fail('SYNTHETIC_INVALID')


@dataclass(frozen=True)
class Scope:
    database: Path
    root: Path
    object_id: str
    request_id: str
    basis: str


def bind_scope(db, object_id, request_id, root=FIXTURE_ROOT):
    if not isinstance(object_id, str) or not re.fullmatch(r'E\d{6,}', object_id):
        fail('SCOPE_REQUIRED')
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', request_id):
        fail('REQUEST_ID_INVALID')
    _, _, basis = checked_snapshot(db, root, object_id)
    return Scope(Path(db).resolve(), Path(root).resolve(), object_id, request_id, basis)


def validate_current(scope):
    if not isinstance(scope, Scope):
        fail('SCOPE_REQUIRED')
    data, refs, basis = checked_snapshot(scope.database, scope.root, scope.object_id)
    if basis != scope.basis:
        fail('CONTEXT_STALE', status=409)
    return data, refs


def invoke_tool(scope, name, arguments, tool_result_id):
    if (not isinstance(name, str) or name not in TOOLS or type(arguments) is not dict or arguments
            or not isinstance(tool_result_id, str) or not re.fullmatch(r'T[1-9]\d*', tool_result_id)):
        fail('TOOL_REJECTED')
    data, refs = validate_current(scope)
    fields = ['event_version', TOOLS[name]] + (['closures', 'coordination_summary'] if name == 'get_handover_destination' else [])
    selected = []
    for ref in refs:
        paths = [p for p in ref['field_paths'] if p in fields]
        if paths:
            selected.append(ref | {'field_paths': paths})
    citations = [ref | {'request_id': scope.request_id, 'domain': 'rescue', 'object_id': scope.object_id,
                       'tool_result_id': tool_result_id, 'citation_id': 'R' + str(i)} for i, ref in enumerate(selected, 1)]
    result = {'request_id': scope.request_id, 'tool_result_id': tool_result_id, 'domain': 'rescue',
              'object_id': scope.object_id, 'environment': 'generated_offline_fixture', 'basis': scope.basis,
              'generated_at': now(), 'tool_version': VERSION, 'projection_version': PROJECTION_VERSION, 'data': {k: data[k] for k in fields},
              'source_versions': [{'kind': r['record_kind'], 'id': r['record_id'], 'version': r['record_version']} for r in selected],
              'citations': citations, 'untrusted_data': True, 'external_allowed': False, 'model_connected': False}
    validate_current(scope)
    return result


def demo(root=FIXTURE_ROOT):
    pack = create_fixture(root)
    with readonly(pack['database']) as con:
        before = database_digest(con)
    results, trace = [], []
    for scene in pack['scenarios']:
        scope = bind_scope(pack['database'], scene['event_id'], 'TOOLS35_' + scene['id'], root)
        for index, name in enumerate(TOOLS, 1):
            value = invoke_tool(scope, name, {}, 'T' + str(index))
            results.append(value)
            trace.append({'request_id': scope.request_id, 'object_id': scope.object_id, 'tool': name,
                          'arguments': {}, 'result_sha256': fingerprint(value), 'basis': scope.basis})
    with readonly(pack['database']) as con:
        after = database_digest(con)
    return pack | {'before_digest': before, 'after_digest': after, 'query_rows_unchanged': before == after,
                   'fixture_creation_writes': True, 'model_requests': 0, 'results': results, 'trace': trace}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Generate eight synthetic rescue scenes and run 24 read-only tools')
    p.add_argument('command', choices=['demo'])
    p.parse_args()
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
