"""Synthetic field evidence and human deadlines. No closure or outbound actions."""
import json

import conflict as c
from notifications import notifications_for

COVERAGE = {'complete', 'partial', 'unknown'}
THREAT = {'reported_ongoing_danger', 'no_current_threat_reported', 'unknown'}
DISPOSITIONS = {'continue_tracking', 'needs_information', 'recommend_end'}


def notification_scope(con, observation, area_id):
    return [n for n in notifications_for(con, observation) if n['snapshot']['draft']['area']['id'] == area_id]


def future(value, instant):
    try:
        if c.timestamp(value) <= c.timestamp(instant):
            raise ValueError('not future')
    except (ValueError, TypeError):
        c.fail('INVALID_DEADLINE', '下次复核期限需带时区且晚于当前时间。')


def tracking_for(con, observation):
    row = con.execute('SELECT * FROM conflict_tracking WHERE observation_id=? ORDER BY id LIMIT 1', (observation['id'],)).fetchone()
    if not row:
        return None
    value = dict(row)
    value['initial'] = json.loads(value.pop('initial_json'))
    value['status'] = 'tracking'
    value['status_label'] = '演示跟踪中（未正式发布）'
    value['overdue'] = c.timestamp(c.now()) >= c.timestamp(value['next_review_at'])
    value['area_stale'] = c.digest(value['initial']['area']) != c.digest(c.AREA)
    value['notifications'] = notification_scope(con, observation, value['area_id'])
    initial_ids = set(value['initial']['notification_ids'])
    value['added_notification_ids'] = [n['id'] for n in value['notifications'] if n['id'] not in initial_ids]
    history = []
    for r in con.execute('SELECT * FROM conflict_field_reviews WHERE tracking_id=? ORDER BY id DESC', (row['id'],)):
        item = dict(r)
        item['payload'] = json.loads(item.pop('payload_json'))
        item['basis'] = json.loads(item.pop('basis_json'))
        history.append(item)
    value['reviews'] = history
    value['latest_urgent'] = bool(history and history[0]['payload']['personnel_threat'] == 'reported_ongoing_danger')
    from tracking_closures import closure_for
    value['closure'] = closure_for(con, observation, row)
    value['status'] = value['closure']['state']
    value['status_label'] = value['closure']['label']
    value['closure_enabled'] = value['closure']['can_submit']
    return value


def change(con, observation, action, payload, request_id):
    common = {'expected_version', 'actor', 'checked', 'responsible', 'next_review_at'}
    fields = {'create_tracking': {'area_id', 'area_version', 'notification_ids', 'reason'},
              'record_field_review': {'expected_tracking_version', 'started_at', 'ended_at', 'reviewer',
                  'source', 'method', 'coverage', 'coverage_note', 'uncovered_note', 'personnel_threat',
                  'conclusion', 'record', 'disposition', 'reason', 'missing_information'}}
    if set(payload) != common | fields[action]:
        c.fail('INVALID_FIELDS', '现场复核字段有误。')
    if payload['checked'] is not True:
        c.fail('FIELD_CHECK_REQUIRED', '请核对本次范围、来源及人工责任。')
    actor = c.text(payload['actor'], '登记人', 100)
    responsible = c.text(payload['responsible'], '后续责任', 500)
    reason = c.text(payload['reason'], '原因', 500)
    instant = c.now()
    future(payload['next_review_at'], instant)
    existing = con.execute('SELECT * FROM conflict_tracking WHERE observation_id=? ORDER BY id LIMIT 1', (observation['id'],)).fetchone()
    if action == 'create_tracking':
        if existing:
            c.fail('TRACKING_EXISTS', '此观测已有演示跟踪，请查看原记录。', 409)
        if (payload['area_id'] != c.AREA['id'] or type(payload['area_version']) is not int
                or payload['area_version'] != c.AREA['record_version'] or not c.AREA['active']):
            c.fail('AREA_CHANGED', '演示区域已变化或不可用，请重新读取核对。', 409)
        ids = payload['notification_ids']
        notices = notification_scope(con, observation, c.AREA['id'])
        if (not isinstance(ids, list) or not ids or any(type(v) is not int for v in ids)
                or len(set(ids)) != len(ids) or set(ids) != {n['id'] for n in notices}):
            c.fail('NOTIFICATION_SCOPE_CHANGED', '请核对本观测区域完整的当前模拟通知清单。', 409)
        frozen = {'area': dict(c.AREA), 'notification_ids': ids, 'notifications': notices,
                  'actor': actor, 'responsible': responsible, 'reason': reason,
                  'next_review_at': payload['next_review_at'], 'request_id': request_id, 'checked': True}
        con.execute('INSERT INTO conflict_tracking(observation_id,area_id,version,created_at,initial_json,responsible,next_review_at) VALUES(?,?,1,?,?,?,?)',
                    (observation['id'], c.AREA['id'], instant, json.dumps(frozen, ensure_ascii=False), responsible, payload['next_review_at']))
        return
    if not existing:
        c.fail('TRACKING_REQUIRED', '请先人工建立演示跟踪。', 409)
    from tracking_closures import closure_for
    if closure_for(con, observation, existing)['state'] == 'closed':
        c.fail('TRACKING_CLOSED', '跟踪已结束，请先有据重新打开再登记现场复核。', 409)
    version = payload['expected_tracking_version']
    if type(version) is not int or version != existing['version']:
        c.fail('TRACKING_VERSION_CONFLICT', '跟踪已有新记录，请重新读取核对。', 409)
    original_area = json.loads(existing['initial_json'])['area']
    if c.digest(original_area) != c.digest(c.AREA):
        c.fail('AREA_CHANGED', '跟踪区域依据变化，需先人工处理范围更正，不能沿用原覆盖。', 409)
    try:
        start, end = c.timestamp(payload['started_at']), c.timestamp(payload['ended_at'])
        if not c.timestamp(existing['created_at']) <= start <= end <= c.timestamp(instant):
            raise ValueError('range')
    except (ValueError, TypeError):
        c.fail('INVALID_FIELD_TIME', '核查起止需带时区，不早于建立跟踪、先开始后结束且不晚于当前时间。')
    for name, allowed in [('coverage', COVERAGE), ('personnel_threat', THREAT), ('disposition', DISPOSITIONS)]:
        if not isinstance(payload[name], str) or payload[name] not in allowed:
            c.fail('INVALID_FIELD', '覆盖、危险或建议分支有误。')
    for name in ('reviewer', 'source', 'method', 'coverage_note', 'conclusion', 'record'):
        c.text(payload[name], name, 100 if name == 'reviewer' else 2000 if name == 'record' else 500)
    for name in ('uncovered_note', 'missing_information'):
        if not isinstance(payload[name], str) or len(payload[name]) > 500:
            c.fail('INVALID_FIELD', '未覆盖说明或资料缺口格式有误。')
    if payload['coverage'] != 'complete':
        c.text(payload['uncovered_note'], '未覆盖说明', 500)
    if payload['disposition'] == 'needs_information':
        c.text(payload['missing_information'], '待补充资料', 500)
    frozen = {'observation_version': observation['record_version'], 'facts': c.facts_for(con, observation),
              'area': dict(c.AREA), 'rule': c.RULE, 'notifications': notification_scope(con, observation, existing['area_id'])}
    con.execute('INSERT INTO conflict_field_reviews(tracking_id,version,payload_json,basis_json,recorded_at,request_id) VALUES(?,?,?,?,?,?)',
                (existing['id'], version + 1, json.dumps(payload, ensure_ascii=False), json.dumps(frozen, ensure_ascii=False), instant, request_id))
    con.execute('UPDATE conflict_tracking SET version=version+1,responsible=?,next_review_at=? WHERE id=?',
                (responsible, payload['next_review_at'], existing['id']))
