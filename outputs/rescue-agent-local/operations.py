"""Synthetic resource rules and human-reviewed task lifecycle. No external messages."""
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta

from storage import ApiError, CN, connect, current_facts, now, ensure_event_open

ACTIVE = ('pending_acceptance', 'accepted', 'on_site', 'cancellation_pending')
OPEN = ('draft',) + ACTIVE
EXTERNAL = {'accept', 'arrive', 'complete', 'reject', 'stop_confirmed'}
TRANSITIONS = {
    'confirm': {'draft': 'pending_acceptance'},
    'accept': {'pending_acceptance': 'accepted'},
    'arrive': {'accepted': 'on_site'},
    'complete': {'on_site': 'completed'},
    'reject': {'pending_acceptance': 'rejected'},
    'cancel': {'draft': 'cancelled', 'pending_acceptance': 'cancelled',
               'accepted': 'cancellation_pending', 'on_site': 'cancellation_pending'},
    'stop_confirmed': {'cancellation_pending': 'cancelled'},
}


def initialize_tasks(con):
    con.executescript('''
      CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        public_id TEXT UNIQUE,
        event_id INTEGER NOT NULL REFERENCES events(id),
        team_id TEXT NOT NULL REFERENCES demo_resources(resource_id),
        category TEXT NOT NULL CHECK(category IN ('birds','mammals')),
        content TEXT NOT NULL,
        facts_json TEXT NOT NULL,
        based_event_version INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('draft','pending_acceptance','accepted','on_site','completed','rejected','cancelled','cancellation_pending')),
        record_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        last_happened_at TEXT NOT NULL
      );
      CREATE UNIQUE INDEX IF NOT EXISTS one_open_task_per_event ON tasks(event_id)
        WHERE status IN ('draft','pending_acceptance','accepted','on_site','cancellation_pending');
      CREATE UNIQUE INDEX IF NOT EXISTS one_active_task_per_team ON tasks(team_id)
        WHERE status IN ('pending_acceptance','accepted','on_site','cancellation_pending');
      CREATE TABLE IF NOT EXISTS task_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES tasks(id),
        action TEXT NOT NULL,
        source TEXT NOT NULL,
        note TEXT NOT NULL,
        verified INTEGER NOT NULL,
        happened_at TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        actor TEXT NOT NULL,
        request_id TEXT NOT NULL,
        submission_key TEXT NOT NULL UNIQUE,
        payload_hash TEXT NOT NULL,
        receipt_json TEXT NOT NULL
      );
    ''')


def event_row(con, public_id):
    row = con.execute('SELECT * FROM events WHERE public_id=?', (public_id,)).fetchone()
    if not row:
        raise ApiError(404, 'NOT_FOUND', '事件不存在。')
    return row


def resource_options(con, row, category):
    if category not in ('birds', 'mammals'):
        raise ApiError(422, 'CATEGORY_REQUIRED', '请由人工选择鸟类或哺乳类需求，系统不自动识别物种。')
    facts = current_facts(con, row)
    latest = con.execute('SELECT verified_json FROM fact_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone()
    verified = json.loads(latest[0]) if latest else []
    blockers = []
    if not facts['location_label'] or 'location_label' not in verified:
        blockers.append('地点尚未有本次核实依据')
    if facts['personnel_risk'] == 'unknown' or 'personnel_risk' not in verified:
        blockers.append('人员安全情况尚未有本次核实依据')
    elif facts['personnel_risk'] == 'possible_danger':
        blockers.append('存在紧迫危险，请按当地应急预案由专业人员处置')
    items = []
    for resource in con.execute('SELECT * FROM demo_resources ORDER BY resource_id'):
        item, reasons = dict(resource), []
        if resource['category'] != category:
            reasons.append('演示能力类别不符')
        if datetime.now(CN) - datetime.fromisoformat(resource['observed_at']) > timedelta(hours=24):
            reasons.append('演示资料超过24小时，需重新联系核实')
        if resource['availability'] == 'busy':
            reasons.append('演示状态为忙碌')
        occupied = con.execute("SELECT public_id FROM tasks WHERE team_id=? AND status IN ('pending_acceptance','accepted','on_site','cancellation_pending')", (resource['resource_id'],)).fetchone()
        if occupied:
            reasons.append(f"已被内部演示任务 {occupied['public_id']} 占用")
        item['eligible'] = not reasons and not blockers
        item['reasons'] = reasons + blockers
        if not item['reasons']:
            item['reasons'] = ['演示能力及资料时效符合；仍需联系确认' if resource['kind'] == 'team' else '演示能力符合；接收意愿、床位及条件均待确认']
        items.append(item)
    return {'event_id': row['public_id'], 'record_version': row['record_version'], 'category': category,
            'synthetic': True, 'queried_at': now(), 'blockers': blockers, 'items': items,
            'reserved': False, 'dispatched': False}


def query_resources(db, public_id, category):
    with connect(db) as con:
        con.execute('BEGIN')
        return resource_options(con, event_row(con, public_id), category)


def task_record(con, row, history=False):
    event = con.execute('SELECT public_id,record_version FROM events WHERE id=?', (row['event_id'],)).fetchone()
    team = con.execute('SELECT name FROM demo_resources WHERE resource_id=?', (row['team_id'],)).fetchone()
    result = {k: row[k] for k in ('public_id','team_id','category','content','based_event_version','status','record_version','created_at','last_happened_at')}
    result.update(event_id=event['public_id'], team_name=team['name'], facts=json.loads(row['facts_json']),
                  facts_stale=row['based_event_version'] != event['record_version'],
                  resource_reserved=row['status'] in ACTIVE, external_notification_sent=False,
                  task_type='field_assessment')
    if history:
        result['history'] = [dict(r) for r in con.execute('SELECT action,source,note,verified,happened_at,recorded_at,actor,request_id FROM task_actions WHERE task_id=? ORDER BY id', (row['id'],))]
    return result


def list_tasks(con, event):
    return [task_record(con, row, history=True) for row in con.execute('SELECT * FROM tasks WHERE event_id=? ORDER BY id DESC', (event['id'],))]


def request_digest(key, scope, payload):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', key):
        raise ApiError(422, 'INVALID_REQUEST_KEY', '缺少有效的任务提交标识。')
    return hashlib.sha256(json.dumps({'scope':scope,'payload':payload}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def replay(con, key, digest):
    old = con.execute('SELECT payload_hash,receipt_json FROM task_actions WHERE submission_key=?', (key,)).fetchone()
    if old:
        if old['payload_hash'] != digest:
            raise ApiError(409, 'IDEMPOTENCY_CONFLICT', '本次任务提交标识已用于其他内容，请核对原结果。')
        return json.loads(old['receipt_json'])


def check_version(value):
    if type(value) is not int or value < 1:
        raise ApiError(422, 'VALIDATION_FAILED', '版本须为正整数。')


def text(value, limit, label):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ApiError(422, 'VALIDATION_FAILED', f'{label}不能为空且最多{limit}字。')
    return value.strip()


def require_candidate(con, event, category, team_id):
    data = resource_options(con, event, category)
    candidate = next((r for r in data['items'] if r['resource_id'] == team_id and r['kind'] == 'team'), None)
    if not candidate:
        raise ApiError(422, 'TEAM_REQUIRED', '请选择有效的演示队伍，接收机构不能作为队伍。')
    if not candidate['eligible']:
        raise ApiError(409, 'RESOURCE_UNAVAILABLE', '不能安排该队伍：' + '；'.join(candidate['reasons']))


def receipt(con, row, action, source, note, verified, happened, key, digest, request_id):
    result = task_record(con, row)
    stamp = now()
    con.execute('''INSERT INTO task_actions(task_id,action,source,note,verified,happened_at,recorded_at,actor,request_id,submission_key,payload_hash,receipt_json)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (row['id'], action, source, note, int(verified), happened, stamp, 'local-demo-duty', request_id, key, digest, json.dumps(result, ensure_ascii=False)))
    con.execute('INSERT INTO audit_entries(event_id,actor,action,created_at,request_id) VALUES(?,?,?,?,?)',
                (row['event_id'], 'local-demo-duty', 'task_' + action, stamp, request_id))
    return result, False


def create_task(db, public_id, payload, key, request_id):
    if not isinstance(payload, dict) or set(payload) != {'team_id','category','content','expected_event_version'}:
        raise ApiError(422, 'VALIDATION_FAILED', '请提交队伍、能力类别、任务内容和当前事件版本。')
    check_version(payload['expected_event_version'])
    team_id = text(payload['team_id'], 40, '队伍编号')
    content = text(payload['content'], 1000, '任务内容')
    digest = request_digest(key, 'create:' + public_id, payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = replay(con, key, digest)
        if old:
            return old, True
        event = event_row(con, public_id)
        ensure_event_open(con, event['id'])
        if event['record_version'] != payload['expected_event_version']:
            raise ApiError(409, 'VERSION_CONFLICT', '事件事实已更新，请重新加载详情并核对任务草稿。')
        if con.execute("SELECT 1 FROM tasks WHERE event_id=? AND status IN ('draft','pending_acceptance','accepted','on_site','cancellation_pending')", (event['id'],)).fetchone():
            raise ApiError(409, 'OPEN_TASK_EXISTS', '该事件已有未结束任务，请先处理当前任务。')
        require_candidate(con, event, payload['category'], team_id)
        stamp = now()
        cursor = con.execute('''INSERT INTO tasks(event_id,team_id,category,content,facts_json,based_event_version,status,created_at,last_happened_at)
                            VALUES(?,?,?,?,?,?,'draft',?,?)''', (event['id'],team_id,payload['category'],content,json.dumps(current_facts(con,event), ensure_ascii=False),event['record_version'],stamp,stamp))
        con.execute('UPDATE tasks SET public_id=? WHERE id=?', (f'T{cursor.lastrowid:06d}', cursor.lastrowid))
        row = con.execute('SELECT * FROM tasks WHERE id=?', (cursor.lastrowid,)).fetchone()
        return receipt(con,row,'create_draft','本地演示值班员','保存草稿，未预留队伍',False,stamp,key,digest,request_id)


def apply_action(db, task_id, payload, key, request_id):
    fields = {'action','expected_task_version','expected_event_version','source','note','happened_at','verified'}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ApiError(422, 'VALIDATION_FAILED', '任务动作字段不完整或包含不支持的字段。')
    action = payload['action']
    if not isinstance(action, str) or action not in TRANSITIONS:
        raise ApiError(422, 'INVALID_ACTION', '不支持此任务动作。')
    check_version(payload['expected_task_version']); check_version(payload['expected_event_version'])
    source, note = text(payload['source'],200,'回报或审阅来源'), text(payload['note'],1000,'动作说明')
    if type(payload['verified']) is not bool or (action in EXTERNAL and not payload['verified']):
        raise ApiError(422, 'EVIDENCE_MISSING', '队伍进度须勾选已核对回报来源后才能推进。')
    try:
        value = payload['happened_at']
        if not isinstance(value,str) or len(value)>40:
            raise ValueError()
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None or stamp > datetime.now(CN):
            raise ValueError()
        happened = stamp.astimezone(CN).isoformat(timespec='seconds')
    except (ValueError,TypeError):
        raise ApiError(422, 'INVALID_TIME', '发生时间须有效、包含时区且不晚于当前时间。')
    digest = request_digest(key, 'action:' + task_id, payload)
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        old = replay(con,key,digest)
        if old:
            return old, True
        row = con.execute('SELECT * FROM tasks WHERE public_id=?', (task_id,)).fetchone()
        if not row:
            raise ApiError(404, 'NOT_FOUND', '任务不存在。')
        if row['record_version'] != payload['expected_task_version']:
            raise ApiError(409, 'VERSION_CONFLICT', '任务进度已变化，请重新加载详情后核对。')
        new_status = TRANSITIONS[action].get(row['status'])
        if not new_status:
            raise ApiError(409, 'INVALID_STATE', '当前任务状态不允许此操作，不能跳过接单或到场。')
        if datetime.fromisoformat(happened) < datetime.fromisoformat(row['last_happened_at']):
            raise ApiError(422, 'INVALID_TIME', '发生时间不能早于该任务上一条已确认记录。')
        event = con.execute('SELECT * FROM events WHERE id=?', (row['event_id'],)).fetchone()
        ensure_event_open(con, event['id'])
        if action in {'confirm','accept','arrive','complete'}:
            if event['record_version'] != payload['expected_event_version'] or row['based_event_version'] != event['record_version']:
                raise ApiError(409, 'FACTS_CHANGED', '任务依据已变化，请停止旧安排并核对最新事实后重新安排。')
        if action == 'confirm':
            require_candidate(con,event,row['category'],row['team_id'])
        try:
            con.execute('UPDATE tasks SET status=?,record_version=record_version+1,last_happened_at=? WHERE id=?', (new_status,happened,row['id']))
        except sqlite3.IntegrityError:
            raise ApiError(409, 'RESOURCE_BUSY', '队伍已被其他活动任务占用，请重新选择。')
        updated = con.execute('SELECT * FROM tasks WHERE id=?', (row['id'],)).fetchone()
        return receipt(con,updated,action,source,note,payload['verified'],happened,key,digest,request_id)
