"""Synthetic observation review and deterministic screening; no model or notices."""
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from storage import ApiError

RULE = 'conflict-demo-v1'
AREA = {'id': 'DEMO-V01', 'name': '演示村活动区', 'rectangle_m': [0, 0, 100, 100], 'record_version': 1, 'active': True}
FIELDS = {'observed_at', 'species_status', 'point_m', 'uncertainty_m', 'personnel_threat'}
LABELS = {'observed_at': '观察时间', 'species_status': '物种', 'point_m': '坐标', 'uncertainty_m': '定位误差', 'personnel_threat': '人员危险情况'}
OUTCOMES = {'urgent_human_attention': '紧急线索待人工', 'needs_verification': '待核实',
            'stale_observation': '线索过时待复核', 'rule_not_applicable': '本规则不适用',
            'boundary_uncertain': '边界不确定待人工', 'suggest_reminder': '建议提醒（未发布）',
            'rule_not_matched': '本次规则未命中（不代表安全）'}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def digest(value):
    try:
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError):
        fail('INVALID_PAYLOAD', '提交值必须是有限数值或有效JSON内容。')


def fail(code, message, status=422):
    raise ApiError(status, code, message)


def text(value, label, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
        fail('INVALID_FIELD', label + '为空或超过长度限制。')
    return value.strip()


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('timestamp')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None or not 2000 <= result.year <= 2100:
        raise ValueError('timestamp timezone')
    return result


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def evaluate(facts, evaluation_at, area=None):
    """Rectangle-only local meter demo. Never a geographic or predictive model."""
    area = AREA if area is None else area
    result = {'rule_version': RULE, 'area': area, 'evaluated_at': evaluation_at, 'draft_allowed': False,
              'model_connected': False, 'notice_created': False, 'parameters': {'max_age_seconds': 1800,
              'attention_distance_m': 300, 'max_uncertainty_m': 50}}
    def finish(outcome, reasons):
        return {**result, 'outcome': outcome, 'label': OUTCOMES[outcome], 'reasons': reasons,
                'draft_allowed': outcome == 'suggest_reminder'}
    if facts.get('personnel_threat') == 'reported_ongoing_danger':
        return finish('urgent_human_attention', ['存在人员正在受威胁的报告线索，请先远离危险并联系现场责任部门或紧急服务；系统未呼叫或派出人员。'])
    missing = sorted(FIELDS - set(facts.get('verified_fields', [])))
    reasons = ['尚未人工核实：' + '、'.join(LABELS[name] for name in missing) + '。'] if missing else []
    try:
        observed = timestamp(facts.get('observed_at'))
        age = (timestamp(evaluation_at) - observed).total_seconds()
        result['age_seconds'] = age
        if age < 0:
            reasons.append('观察时间晚于评估时间。')
    except (ValueError, TypeError):
        age = None
        reasons.append('观察时间未知或格式无效。')
    point, uncertainty = facts.get('point_m'), facts.get('uncertainty_m')
    if (not isinstance(point, list) or len(point) != 2 or any(not finite(v) or abs(v) > 100000 for v in point)
            or facts.get('coordinate_system') != 'synthetic_local_meters'):
        reasons.append('需要有效的合成平面米制坐标。')
    if not finite(uncertainty) or not 0 <= uncertainty <= 50:
        reasons.append('定位误差未知、为负数或超过50米。')
    if facts.get('species_status') not in ('verified_wild_boar', 'verified_other_species'):
        reasons.append('物种尚未人工核实。')
    if facts.get('personnel_threat') != 'no_current_threat_reported':
        reasons.append('人员危险情况尚待核实。')
    if not area.get('active'):
        reasons.append('演示重点区域不可用。')
    if reasons:
        return finish('needs_verification', reasons)
    if age > 1800:
        return finish('stale_observation', ['观测超过30分钟，需补充新的现场观测，不以录入时间替代。'])
    if facts['species_status'] == 'verified_other_species':
        return finish('rule_not_applicable', ['已核实为其他物种，不能套用野猪演示规则。'])
    left, bottom, right, top = area['rectangle_m']
    x, y = point
    distance = math.dist(point, [min(max(x, left), right), min(max(y, bottom), top)])
    lower, upper = max(0, distance - uncertainty), distance + uncertainty
    result.update(distance_m=distance, range_m=[lower, upper])
    if upper <= 300:
        return finish('suggest_reminder', ['位置误差范围命中演示关注距离；仅给出建议，未创建提醒或通知。'])
    if lower > 300:
        return finish('rule_not_matched', ['本次合成规则未命中，不证明现场安全。'])
    return finish('boundary_uncertain', ['位置误差范围跨越300米边界，需要人工核查。'])


class Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def connect(db):
    con = sqlite3.connect(db, timeout=5, factory=Connection)
    con.row_factory = sqlite3.Row
    return con


def initialize(db):
    db = Path(db)
    if db.name != 'conflict.sqlite3':
        fail('SEPARATE_DATABASE_REQUIRED', '预警服务只接受独立的conflict.sqlite3，不能使用救护库。')
    db.parent.mkdir(parents=True, exist_ok=True)
    with connect(db) as con:
        # Refuse an existing unrelated database before adding any tables.
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        base_tables = {'conflict_observations', 'conflict_reviews', 'conflict_evaluations', 'conflict_receipts'}
        draft_tables = base_tables | {'conflict_drafts', 'conflict_draft_history'}
        notice_tables = draft_tables | {'conflict_notifications', 'conflict_notification_attempts'}
        feedback_tables = notice_tables | {'conflict_received_feedback'}
        field_tables = feedback_tables | {'conflict_tracking', 'conflict_field_reviews'}
        if tables and tables not in (base_tables, draft_tables, notice_tables, feedback_tables,
                                    field_tables, field_tables | {'conflict_tracking_actions'}):
            fail('SEPARATE_DATABASE_REQUIRED', '此文件不是独立预警库，不予修改。')
        con.executescript('''
        CREATE TABLE IF NOT EXISTS conflict_observations(id INTEGER PRIMARY KEY, public_id TEXT UNIQUE,
          source_type TEXT NOT NULL, source_record_id TEXT NOT NULL, original_json TEXT NOT NULL,
          recorded_at TEXT NOT NULL, record_version INTEGER NOT NULL, UNIQUE(source_type, source_record_id));
        CREATE TABLE IF NOT EXISTS conflict_reviews(id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL,
          record_version INTEGER NOT NULL, payload_json TEXT NOT NULL, recorded_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conflict_evaluations(id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL,
          record_version INTEGER NOT NULL, basis TEXT NOT NULL, result_json TEXT NOT NULL, request_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conflict_receipts(request_key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
          response_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conflict_drafts(id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL,
          area_id TEXT NOT NULL, version INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
          UNIQUE(observation_id, area_id));
        CREATE TABLE IF NOT EXISTS conflict_draft_history(id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL,
          version INTEGER NOT NULL, action TEXT NOT NULL, snapshot_json TEXT NOT NULL,
          request_id TEXT NOT NULL, recorded_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS conflict_notifications(id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL,
          draft_id INTEGER NOT NULL, draft_version INTEGER NOT NULL, version INTEGER NOT NULL,
          status TEXT NOT NULL, snapshot_json TEXT NOT NULL, UNIQUE(draft_id,draft_version));
        CREATE TABLE IF NOT EXISTS conflict_notification_attempts(id INTEGER PRIMARY KEY, notification_id INTEGER NOT NULL,
          attempt_number INTEGER NOT NULL, scenario TEXT NOT NULL, initial_status TEXT NOT NULL,
          final_status TEXT, payload_json TEXT NOT NULL, request_id TEXT NOT NULL, recorded_at TEXT NOT NULL,
          resolution_json TEXT, UNIQUE(notification_id,attempt_number));
        CREATE TABLE IF NOT EXISTS conflict_received_feedback(id INTEGER PRIMARY KEY, notification_id INTEGER NOT NULL,
          payload_json TEXT NOT NULL, recorded_at TEXT NOT NULL, request_id TEXT NOT NULL,
          void_json TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS conflict_one_active_feedback ON conflict_received_feedback(notification_id) WHERE void_json IS NULL;
        CREATE TABLE IF NOT EXISTS conflict_tracking(id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL,
          area_id TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL, initial_json TEXT NOT NULL,
          responsible TEXT NOT NULL, next_review_at TEXT NOT NULL, UNIQUE(observation_id,area_id));
        CREATE TABLE IF NOT EXISTS conflict_field_reviews(id INTEGER PRIMARY KEY, tracking_id INTEGER NOT NULL,
          version INTEGER NOT NULL, payload_json TEXT NOT NULL, basis_json TEXT NOT NULL,
          recorded_at TEXT NOT NULL, request_id TEXT NOT NULL, UNIQUE(tracking_id,version));
        CREATE TABLE IF NOT EXISTS conflict_tracking_actions(id INTEGER PRIMARY KEY, tracking_id INTEGER NOT NULL,
          version INTEGER NOT NULL, action TEXT NOT NULL, payload_json TEXT NOT NULL, basis_json TEXT NOT NULL,
          recorded_at TEXT NOT NULL, request_id TEXT NOT NULL, UNIQUE(tracking_id,version));
        ''')


def row(con, public_id):
    value = con.execute('SELECT * FROM conflict_observations WHERE public_id=?', (public_id,)).fetchone()
    if not value:
        fail('NOT_FOUND', '观测不存在。', 404)
    return value


def facts_for(con, observation):
    review = con.execute('SELECT * FROM conflict_reviews WHERE observation_id=? ORDER BY id DESC LIMIT 1', (observation['id'],)).fetchone()
    original = json.loads(observation['original_json'])
    facts = {'observed_at': original['observed_at'], 'personnel_threat': original['personnel_threat'],
             'species_status': 'unverified', 'point_m': None, 'uncertainty_m': None,
             'coordinate_system': 'synthetic_local_meters', 'verified_fields': []}
    if review:
        facts.update(json.loads(review['payload_json'])['facts'])
        if 'personnel_threat' not in facts['verified_fields'] and original['personnel_threat'] == 'reported_ongoing_danger':
            facts['personnel_threat'] = 'reported_ongoing_danger'
    return facts


def detail(con, public_id):
    observation = row(con, public_id)
    result = dict(observation)
    result['original'] = json.loads(result.pop('original_json'))
    result['facts'] = facts_for(con, observation)
    result['reviews'] = [{**dict(r), 'payload': json.loads(r['payload_json'])} for r in con.execute(
        'SELECT * FROM conflict_reviews WHERE observation_id=? ORDER BY id DESC', (observation['id'],))]
    evaluations = []
    for r in con.execute('SELECT * FROM conflict_evaluations WHERE observation_id=? ORDER BY id DESC', (observation['id'],)):
        value = dict(r)
        value['result'] = json.loads(value.pop('result_json'))
        value['basis_stale'] = r['record_version'] != observation['record_version'] or r['basis'] != basis(con, observation)
        original_age = value['result'].get('age_seconds')
        value['time_stale'] = original_age is not None and 0 <= original_age <= 1800 and (
            timestamp(now()) - timestamp(value['result']['evaluated_at'])).total_seconds() + original_age > 1800
        evaluations.append(value)
    result['evaluations'] = evaluations
    from reminders import drafts_for
    result['reminders'] = drafts_for(con, observation)
    from notifications import notifications_for
    result['notifications'] = notifications_for(con, observation)
    from field_reviews import tracking_for
    result['tracking'] = tracking_for(con, observation)
    return result


def basis(con, observation):
    return digest({'facts': facts_for(con, observation), 'version': observation['record_version'], 'area': AREA, 'rule': RULE})


def perform(db, action, public_id, payload, key, request_id):
    if not isinstance(payload, dict):
        fail('INVALID_PAYLOAD', '需要对象格式。')
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', key):
        fail('REQUEST_KEY_REQUIRED', '需要有效的请求编号。')
    encoded = digest([action, public_id, payload])
    with connect(db) as con:
        con.execute('BEGIN IMMEDIATE')
        source_replayed = False
        previous = con.execute('SELECT * FROM conflict_receipts WHERE request_key=?', (key,)).fetchone()
        if previous:
            if previous['payload_hash'] != encoded:
                fail('REQUEST_CONFLICT', '同一请求编号内容已变化，请核对原回执。', 409)
            return json.loads(previous['response_json']), True
        if action == 'create':
            if set(payload) != {'description', 'source_type', 'source_record_id', 'observed_at', 'personnel_threat'}:
                fail('INVALID_FIELDS', '登记字段有误。')
            payload = dict(payload)
            for name, limit in [('description', 2000), ('source_record_id', 100)]:
                payload[name] = text(payload[name], name, limit)
            if payload['source_type'] not in ('camera', 'patrol', 'public') or payload['personnel_threat'] not in ('unknown', 'reported_ongoing_danger', 'no_current_threat_reported'):
                fail('INVALID_FIELD', '来源或人员危险情况有误。')
            if payload['observed_at'] is not None:
                try:
                    timestamp(payload['observed_at'])
                except ValueError:
                    fail('INVALID_TIME', '观察时间需要日期、时间及明确时区。')
            existing = con.execute('SELECT * FROM conflict_observations WHERE source_type=? AND source_record_id=?',
                                   (payload['source_type'], payload['source_record_id'])).fetchone()
            if existing:
                if json.loads(existing['original_json']) != payload:
                    fail('SOURCE_CONFLICT', '同一来源编号内容不同，原始记录保留，请核对或在核实阶段修订事实。', 409)
                public_id = existing['public_id']
                source_replayed = True
            else:
                cursor = con.execute('INSERT INTO conflict_observations(source_type,source_record_id,original_json,recorded_at,record_version) VALUES(?,?,?,?,1)',
                                     (payload['source_type'], payload['source_record_id'], json.dumps(payload, ensure_ascii=False), now()))
                public_id = 'O' + str(cursor.lastrowid).zfill(6)
                con.execute('UPDATE conflict_observations SET public_id=? WHERE id=?', (public_id, cursor.lastrowid))
        else:
            observation = row(con, public_id)
            if type(payload.get('expected_version')) is not int or payload['expected_version'] != observation['record_version']:
                fail('VERSION_CONFLICT', '观测依据已变化，请重新读取。', 409)
            if action in ('submit_tracking_closure', 'confirm_tracking_closure', 'withdraw_tracking_closure', 'reopen_tracking'):
                from tracking_closures import change
                change(con, observation, action.split('_')[0], payload, request_id)
            elif action in ('create_tracking', 'record_field_review'):
                from field_reviews import change
                change(con, observation, action, payload, request_id)
            elif action in ('record_feedback', 'void_feedback'):
                from received_feedback import change
                change(con, observation, action, payload, request_id)
            elif action in ('confirm_notification', 'attempt_notification', 'resolve_notification'):
                from notifications import change
                change(con, observation, action, payload, request_id)
            elif action in ('draft', 'revise_draft', 'review_draft'):
                from reminders import change
                change(con, observation, action, payload, request_id)
            elif action == 'review':
                if set(payload) != {'expected_version', 'facts', 'reviewer', 'source', 'reason'}:
                    fail('INVALID_FIELDS', '核实字段有误。')
                for name in ('reviewer', 'source', 'reason'):
                    text(payload[name], name, 500 if name != 'reviewer' else 100)
                facts = payload['facts']
                if not isinstance(facts, dict) or set(facts) != FIELDS | {'coordinate_system', 'verified_fields'}:
                    fail('INVALID_FIELDS', '事实字段有误。')
                verified = facts['verified_fields']
                if not isinstance(verified, list) or any(not isinstance(v, str) or v not in FIELDS for v in verified) or len(set(verified)) != len(verified):
                    fail('INVALID_FIELDS', '核实标记有误。')
                if facts['species_status'] not in ('unverified', 'verified_wild_boar', 'verified_other_species') or facts['personnel_threat'] not in ('unknown', 'reported_ongoing_danger', 'no_current_threat_reported'):
                    fail('INVALID_FIELD', '物种或人员安全状态有误。')
                if facts['coordinate_system'] != 'synthetic_local_meters':
                    fail('INVALID_COORDINATES', '只接受合成平面米制坐标。')
                if facts['observed_at'] is not None:
                    try:
                        timestamp(facts['observed_at'])
                    except ValueError:
                        fail('INVALID_TIME', '观察时间格式有误。')
                point = facts['point_m']
                if point is not None and (not isinstance(point, list) or len(point) != 2 or any(not finite(v) or abs(v) > 100000 for v in point)):
                    fail('INVALID_COORDINATES', '坐标必须是正负100000米内的两个有限数值。')
                uncertainty = facts['uncertainty_m']
                if uncertainty is not None and (not finite(uncertainty) or not 0 <= uncertainty <= 100000):
                    fail('INVALID_COORDINATES', '误差必须是0到100000米内的有限数值。')
                con.execute('INSERT INTO conflict_reviews(observation_id,record_version,payload_json,recorded_at) VALUES(?,?,?,?)',
                            (observation['id'], observation['record_version'] + 1, json.dumps(payload, ensure_ascii=False), now()))
                con.execute('UPDATE conflict_observations SET record_version=record_version+1 WHERE id=?', (observation['id'],))
            elif action == 'evaluate':
                if set(payload) != {'expected_version'}:
                    fail('INVALID_FIELDS', '评估仅接受当前依据版本。')
                result = evaluate(facts_for(con, observation), now())
                con.execute('INSERT INTO conflict_evaluations(observation_id,record_version,basis,result_json,request_id) VALUES(?,?,?,?,?)',
                            (observation['id'], observation['record_version'], basis(con, observation), json.dumps(result, ensure_ascii=False), request_id))
            else:
                fail('NOT_IMPLEMENTED', '尚未实现该操作。', 404)
        response = {'public_id': public_id, 'record_version': row(con, public_id)['record_version'], 'request_id': request_id}
        con.execute('INSERT INTO conflict_receipts VALUES(?,?,?)', (key, encoded, json.dumps(response)))
        return response, source_replayed
