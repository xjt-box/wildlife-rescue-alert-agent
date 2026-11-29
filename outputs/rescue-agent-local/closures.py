"""Local human coordination closure, independent of animal health and raw report status."""
import hashlib
import json

from storage import ApiError, connect, current_facts, now
from operations import OPEN, check_version, event_row, request_digest, text

BRANCHES = ('transferred', 'not_found', 'no_rescue_needed')
FIELDS = {'branch', 'task_id', 'finding', 'evidence_ref', 'followup', 'responsible'}


def initialize_closures(con):
    con.executescript('''
      CREATE TABLE IF NOT EXISTS closures (
        id INTEGER PRIMARY KEY AUTOINCREMENT, public_id TEXT UNIQUE,
        event_id INTEGER NOT NULL REFERENCES events(id),
        fields_json TEXT NOT NULL, basis_json TEXT NOT NULL, basis_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','confirmed','withdrawn','reopened')),
        record_version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
        confirmed_at TEXT
      );
      CREATE UNIQUE INDEX IF NOT EXISTS one_current_closure ON closures(event_id)
        WHERE status IN ('pending','confirmed');
      CREATE TABLE IF NOT EXISTS closure_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, closure_id INTEGER NOT NULL REFERENCES closures(id),
        action TEXT NOT NULL, source TEXT NOT NULL, note TEXT NOT NULL,
        outcome_verified INTEGER NOT NULL, followup_verified INTEGER NOT NULL,
        recorded_at TEXT NOT NULL, actor TEXT NOT NULL, request_id TEXT NOT NULL,
        submission_key TEXT NOT NULL UNIQUE, payload_hash TEXT NOT NULL, receipt_json TEXT NOT NULL
      );
    ''')


def basis(con, event):
    # Include all records and versions, even terminated/corrected records, to invalidate old reviews.
    tasks = [dict(r) for r in con.execute('SELECT * FROM tasks WHERE event_id=? ORDER BY id', (event['id'],))]
    handovers = [dict(r) for r in con.execute('SELECT * FROM handovers WHERE event_id=? ORDER BY id', (event['id'],))]
    latest = con.execute('SELECT verified_json FROM fact_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1', (event['id'],)).fetchone()
    return {'event_version': event['record_version'], 'facts': current_facts(con, event),
            'verified_fields': json.loads(latest[0]) if latest else [], 'tasks': tasks, 'handovers': handovers}


def basis_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def blockers(value, branch, task_id):
    problems = []
    facts, verified = value['facts'], value['verified_fields']
    for name, label in [('location_label', '地点'), ('observed_at', '观察时间'), ('animal_description', '动物描述'), ('personnel_risk', '人员安全')]:
        if name not in verified or not facts[name] or facts[name] == 'unknown':
            problems.append(label + '尚无本次核实依据')
    if facts['personnel_risk'] == 'possible_danger':
        problems.append('仍记录紧迫人身危险，须先核实处置结果，不能正常结案')
    if any(t['status'] in OPEN for t in value['tasks']):
        problems.append('仍有未结束任务（包括草稿或等待停止确认）')
    task = next((t for t in value['tasks'] if t['public_id'] == task_id), None)
    if not task or task['status'] != 'completed':
        problems.append('请选择本事件已完成的现场任务作为结论依据')
    valid = [h for h in value['handovers'] if h['status'] != 'voided']
    if any(h['status'] == 'pending' for h in valid):
        problems.append('交接草稿尚待核实；须先确认或按依据作废纠错')
    confirmed = next((h for h in valid if h['status'] == 'confirmed'), None)
    if branch == 'transferred':
        if not confirmed:
            problems.append('移交分支缺少有效已确认整批交接')
        else:
            if confirmed['based_event_version'] != value['event_version']:
                problems.append('确认交接后事实已变化，需先核对并更正交接依据')
            if task and confirmed['task_id'] != task['id']:
                problems.append('交接与所选现场任务不一致')
            if 'quantity' not in verified or facts['quantity'] is None or json.loads(confirmed['fields_json'])['quantity'] != facts['quantity']:
                problems.append('整批数量缺少本次核实或与交接不符')
    elif confirmed:
        problems.append('已有已确认交接，不可选择无需移交的结案分支')
    return problems


def check(con, event, branch, task_id):
    if branch not in BRANCHES:
        raise ApiError(422, 'INVALID_BRANCH', '请选择有效的结案分支。')
    value = basis(con, event)
    items = blockers(value, branch, task_id)
    from storage import ensure_event_open
    try:
        ensure_event_open(con, event['id'])
    except ApiError:
        items.append('事件已协调结案，需先说明原因重新处理')
    return {'event_id': event['public_id'], 'event_version': event['record_version'],
            'branch': branch, 'task_id': task_id, 'blockers': items, 'eligible': not items,
            'message': '仅核对已保存事实与分支条件；仍需填写结论、材料引用、后续安排与责任人，并由人工确认。'}


def record(con, row, history=False):
    event = event_row(con, con.execute('SELECT public_id FROM events WHERE id=?', (row['event_id'],)).fetchone()[0])
    result = {k: row[k] for k in ('public_id', 'status', 'record_version', 'created_at', 'confirmed_at')}
    result.update(event_id=event['public_id'], fields=json.loads(row['fields_json']),
                  basis=json.loads(row['basis_json']), basis_stale=row['basis_hash'] != basis_hash(basis(con, event)),
                  animal_recovered_inferred=False, external_notification_sent=False)
    if history:
        result['history'] = []
        for entry in con.execute('SELECT action,source,note,outcome_verified,followup_verified,recorded_at,actor,request_id,receipt_json FROM closure_actions WHERE closure_id=? ORDER BY id', (row['id'],)):
            item = dict(entry); item['snapshot'] = json.loads(item.pop('receipt_json')); result['history'].append(item)
    return result


def coordination(con, event):
    rows = list(con.execute('SELECT * FROM closures WHERE event_id=? ORDER BY id DESC', (event['id'],)))
    current = next((r for r in rows if r['status'] in ('pending', 'confirmed')), None)
    return {'status': 'closed' if current and current['status'] == 'confirmed' else 'pending_review' if current else 'open',
            'records': [record(con, r, True) for r in rows]}


def replay(con, key, digest):
    old = con.execute('SELECT payload_hash,receipt_json FROM closure_actions WHERE submission_key=?', (key,)).fetchone()
    if old:
        if old['payload_hash'] != digest:
            raise ApiError(409, 'IDEMPOTENCY_CONFLICT', '该结案提交标识已用于其他内容，请核对原结果。')
        return json.loads(old['receipt_json'])


def receipt(con, row, action, payload, key, digest, request_id):
    result = record(con, row); stamp = now()
    con.execute('''INSERT INTO closure_actions(closure_id,action,source,note,outcome_verified,followup_verified,recorded_at,actor,request_id,submission_key,payload_hash,receipt_json)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (row['id'], action, payload['source'].strip(), payload['note'].strip(),
                   int(payload.get('outcome_verified', False)), int(payload.get('followup_verified', False)), stamp,
                   'local-demo-duty', request_id, key, digest, json.dumps(result, ensure_ascii=False)))
    con.execute('INSERT INTO audit_entries(event_id,actor,action,created_at,request_id) VALUES(?,?,?,?,?)',
                (row['event_id'], 'local-demo-duty', 'closure_' + action, stamp, request_id))
    return result, False


def submit_closure(db, event_id, payload, key, request_id):
    if not isinstance(payload, dict) or set(payload) != {'expected_event_version', 'fields', 'source', 'note'}:
        raise ApiError(422, 'VALIDATION_FAILED', '结案审阅字段不完整或包含不支持的字段。')
    check_version(payload['expected_event_version'])
    fields = payload['fields']
    if not isinstance(fields, dict) or set(fields) != FIELDS or fields['branch'] not in BRANCHES:
        raise ApiError(422, 'VALIDATION_FAILED', '请填写完整的结案分支及审阅字段。')
    field_limits = [('task_id', 40, '关联任务'), ('finding', 1000, '结论／处置结果'),
                    ('evidence_ref', 200, '结论材料引用'), ('followup', 1000, '后续安排'),
                    ('responsible', 100, '后续责任人／单位')]
    for name, limit, label in field_limits:
        text(fields[name], limit, label)
    for name, limit in [('source', 200), ('note', 1000)]:
        text(payload[name], limit, name)
    digest = request_digest(key, 'closure-submit:' + event_id, payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = replay(con, key, digest)
        if old: return old, True
        event = event_row(con, event_id)
        if event['record_version'] != payload['expected_event_version']:
            raise ApiError(409, 'VERSION_CONFLICT', '事件已更新，请刷新并重新核对结案依据。')
        if con.execute("SELECT 1 FROM closures WHERE event_id=? AND status IN ('pending','confirmed')", (event['id'],)).fetchone():
            raise ApiError(409, 'CLOSURE_EXISTS', '已有待审或已结案记录；请先撤回审阅或重新处理。')
        value = basis(con, event); gaps = blockers(value, fields['branch'], fields['task_id'])
        if gaps:
            raise ApiError(422, 'CLOSURE_BLOCKED', '暂不满足结案条件：' + '；'.join(gaps), {'blockers': gaps})
        cursor = con.execute("INSERT INTO closures(event_id,fields_json,basis_json,basis_hash,status,created_at) VALUES(?,?,?,?,'pending',?)",
                             (event['id'], json.dumps({k: v.strip() for k, v in fields.items()}, ensure_ascii=False), json.dumps(value, ensure_ascii=False), basis_hash(value), now()))
        con.execute('UPDATE closures SET public_id=? WHERE id=?', (f'C{cursor.lastrowid:06d}', cursor.lastrowid))
        return receipt(con, con.execute('SELECT * FROM closures WHERE id=?', (cursor.lastrowid,)).fetchone(), 'submit', payload, key, digest, request_id)


def apply_closure_action(db, public_id, payload, key, request_id):
    keys = {'action', 'expected_closure_version', 'expected_event_version', 'source', 'note', 'outcome_verified', 'followup_verified'}
    if not isinstance(payload, dict) or set(payload) != keys or payload['action'] not in ('confirm', 'withdraw', 'reopen'):
        raise ApiError(422, 'INVALID_ACTION', '结案操作字段不完整或操作不支持。')
    for name in ['expected_closure_version', 'expected_event_version']: check_version(payload[name])
    for name in ['outcome_verified', 'followup_verified']:
        if type(payload[name]) is not bool: raise ApiError(422, 'VALIDATION_FAILED', '核对声明必须为明确的是或否。')
    for name, limit in [('source', 200), ('note', 1000)]: text(payload[name], limit, name)
    digest = request_digest(key, 'closure-action:' + public_id, payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = replay(con, key, digest)
        if old: return old, True
        row = con.execute('SELECT * FROM closures WHERE public_id=?', (public_id,)).fetchone()
        if not row: raise ApiError(404, 'NOT_FOUND', '结案审阅不存在。')
        event = con.execute('SELECT * FROM events WHERE id=?', (row['event_id'],)).fetchone()
        if row['record_version'] != payload['expected_closure_version'] or event['record_version'] != payload['expected_event_version']:
            raise ApiError(409, 'VERSION_CONFLICT', '事件或结案记录已变化，请刷新后核对。')
        action = payload['action']
        expected = 'confirmed' if action == 'reopen' else 'pending'
        if row['status'] != expected: raise ApiError(409, 'INVALID_STATE', '当前状态不允许此结案操作。')
        if action == 'confirm':
            value = basis(con, event); fields = json.loads(row['fields_json'])
            if row['basis_hash'] != basis_hash(value):
                raise ApiError(409, 'BASIS_CHANGED', '审阅依据已变化，请撤回后按最新事实重新提交。')
            gaps = blockers(value, fields['branch'], fields['task_id'])
            if gaps: raise ApiError(422, 'CLOSURE_BLOCKED', '；'.join(gaps))
            if not payload['outcome_verified'] or not payload['followup_verified']:
                raise ApiError(422, 'EVIDENCE_MISSING', '请分别核对结论及材料依据、后续安排及责任人。')
            con.execute("UPDATE closures SET status='confirmed',confirmed_at=?,record_version=record_version+1 WHERE id=?", (now(), row['id']))
        else:
            con.execute('UPDATE closures SET status=?,record_version=record_version+1 WHERE id=?', ('reopened' if action == 'reopen' else 'withdrawn', row['id']))
        return receipt(con, con.execute('SELECT * FROM closures WHERE id=?', (row['id'],)).fetchone(), action, payload, key, digest, request_id)
