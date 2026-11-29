"""Human closure of a synthetic tracking record, with version and time gates."""
import json

import conflict as c

LABELS = {'tracking': '演示跟踪中（未正式发布）', 'pending': '待人工确认结束', 'closed': '本次演示跟踪已结束'}


def latest_danger_time(con, tracking_id, version=None):
    times = [p['ended_at'] for row in con.execute('SELECT version,payload_json FROM conflict_field_reviews WHERE tracking_id=?', (tracking_id,))
             if version is None or row['version'] <= version
             for p in [json.loads(row['payload_json'])] if p['personnel_threat'] == 'reported_ongoing_danger']
    return max(times, key=c.timestamp) if times else None


def history_for(con, tracking_id):
    result = []
    for row in con.execute('SELECT * FROM conflict_tracking_actions WHERE tracking_id=? ORDER BY id DESC', (tracking_id,)):
        item = dict(row)
        item['payload'] = json.loads(item.pop('payload_json'))
        item['basis'] = json.loads(item.pop('basis_json'))
        result.append(item)
    return result


def basis_for(con, observation, tracking):
    from field_reviews import notification_scope
    notices = notification_scope(con, observation, tracking['area_id'])
    # Display-only age flags change with wall time; explicit confirmation deadlines guard time.
    for notice in notices:
        notice.pop('time_stale', None)
        notice.pop('basis_stale', None)
    drafts = [dict(r) for r in con.execute('SELECT * FROM conflict_drafts WHERE observation_id=? ORDER BY id', (observation['id'],))]
    field = con.execute('SELECT * FROM conflict_field_reviews WHERE tracking_id=? ORDER BY id DESC LIMIT 1', (tracking['id'],)).fetchone()
    return {'observation_version': observation['record_version'], 'facts': c.facts_for(con, observation),
            'area': dict(c.AREA), 'rule': c.RULE, 'tracking_version': tracking['version'],
            'responsible': tracking['responsible'], 'next_review_at': tracking['next_review_at'],
            'field': dict(field) if field else None, 'latest_danger_at': latest_danger_time(con, tracking['id']),
            'drafts': drafts, 'notifications': notices}


def eligibility(basis):
    reasons = []
    field = basis['field']
    facts = basis['facts']
    if facts.get('personnel_threat') != 'no_current_threat_reported' or 'personnel_threat' not in facts.get('verified_fields', []):
        reasons.append('当前观测人员危险未明确核实为无当前报告。')
    if not field:
        return reasons + ['尚无现场复核。']
    p = json.loads(field['payload_json'])
    prior = json.loads(field['basis_json'])
    if p['disposition'] != 'recommend_end' or p['coverage'] != 'complete' or p['personnel_threat'] != 'no_current_threat_reported' or p['missing_information'].strip():
        reasons.append('最新复核需建议结束、完整覆盖、无当前危险报告且无资料缺口。')
    if any(prior[k] != basis[k] for k in ('observation_version', 'facts', 'area', 'rule')):
        reasons.append('复核后的观测、区域或规则已变化，请重新现场复核。')
    try:
        if c.timestamp(p['ended_at']) < c.timestamp(facts.get('observed_at')):
            reasons.append('现场复核早于最新观测。')
    except (ValueError, TypeError):
        reasons.append('最新观察时间不明确。')
    if basis['latest_danger_at'] and c.timestamp(basis['latest_danger_at']) > c.timestamp(p['ended_at']):
        reasons.append('存在晚于本次复核的危险记录，请补充复核。')
    if c.timestamp(c.now()) >= c.timestamp(basis['next_review_at']):
        reasons.append('已到下次复核期限，请重新复核。')
    return reasons


def closure_for(con, observation, tracking):
    history = history_for(con, tracking['id'])
    latest = history[0] if history else None
    basis = basis_for(con, observation, tracking)
    changed = []
    if latest and latest['action'] in ('submit', 'confirm'):
        reference = dict(latest['basis'])
        if 'latest_danger_at' not in reference:
            reference['latest_danger_at'] = latest_danger_time(con, tracking['id'], reference['tracking_version'])
        changed = [key for key in basis if basis[key] != reference.get(key)]
    expired = bool(latest and latest['action'] == 'submit' and c.timestamp(c.now()) >= c.timestamp(latest['payload']['confirm_by']))
    state = 'closed' if latest and latest['action'] == 'confirm' else 'pending' if latest and latest['action'] == 'submit' and not changed and not expired else 'tracking'
    unresolved = [n for n in basis['notifications'] if n['status'] != 'delivered' or not n['received_confirmed']]
    reasons = eligibility(basis)
    reopened = next((h for h in history if h['action'] == 'reopen'), None)
    if reopened and (not basis['field'] or basis['field']['version'] <= reopened['basis']['tracking_version']):
        reasons.append('重新打开后需补充新的现场复核。')
    return {'state': state, 'label': LABELS[state], 'version': latest['version'] if latest else 0,
            'history': history, 'basis': basis, 'basis_digest': c.digest(basis),
            'changed_fields': changed, 'expired': expired, 'unresolved_notifications': unresolved,
            'blockers': reasons, 'can_submit': state == 'tracking' and not reasons,
            'can_confirm': state == 'pending', 'can_withdraw': bool(latest and latest['action'] == 'submit'),
            'evidence_changed_after_close': state == 'closed' and bool(changed)}


def change(con, observation, action, payload, request_id):
    from field_reviews import future
    common = {'expected_version', 'expected_tracking_version', 'expected_closure_version', 'actor', 'reason'}
    fields = {'submit': {'expected_basis', 'checked_signals', 'responsible', 'confirm_by', 'unresolved'},
              'confirm': {'expected_basis', 'checked_evidence', 'checked_unresolved'},
              'withdraw': set(), 'reopen': {'responsible', 'next_review_at', 'source'}}
    if set(payload) != common | fields[action]:
        c.fail('INVALID_FIELDS', '结束审阅字段有误。')
    c.text(payload['actor'], '操作人', 100)
    c.text(payload['reason'], '说明', 500)
    tracking = con.execute('SELECT * FROM conflict_tracking WHERE observation_id=? ORDER BY id LIMIT 1', (observation['id'],)).fetchone()
    if not tracking:
        c.fail('TRACKING_REQUIRED', '请先建立演示跟踪。', 409)
    value = closure_for(con, observation, tracking)
    for name, version in [('expected_tracking_version', tracking['version']), ('expected_closure_version', value['version'])]:
        if type(payload[name]) is not int or payload[name] != version:
            c.fail('CLOSURE_VERSION_CONFLICT', '跟踪或结束记录已变化，请重新读取。', 409)
    if action in ('submit', 'confirm') and payload['expected_basis'] != value['basis_digest']:
        c.fail('CLOSURE_BASIS_CHANGED', '结束依据已变化，请重新读取并核对。', 409)
    instant = c.now()
    if action == 'submit':
        if not value['can_submit']:
            c.fail('CLOSURE_BLOCKED', '不能提交结束建议：' + ('；'.join(value['blockers']) or '请先撤回或重新打开。'), 409)
        if payload['checked_signals'] is not True:
            c.fail('CHECK_REQUIRED', '请人工核对尚未录入的新观测与危险线索。')
        c.text(payload['responsible'], '后续责任', 500)
        future(payload['confirm_by'], instant)
        if c.timestamp(payload['confirm_by']) > c.timestamp(tracking['next_review_at']):
            c.fail('INVALID_CONFIRM_DEADLINE', '最晚确认时点不得晚于下次复核期限。')
        plans = payload['unresolved']
        if not isinstance(plans, list) or any(not isinstance(p, dict) or set(p) != {'notification_id', 'reason', 'responsible'} for p in plans):
            c.fail('INVALID_UNRESOLVED', '未完成通知需要逐条说明与责任。')
        ids = [p['notification_id'] for p in plans]
        if any(type(v) is not int for v in ids) or len(set(ids)) != len(ids) or set(ids) != {n['id'] for n in value['unresolved_notifications']}:
            c.fail('UNRESOLVED_SCOPE_CHANGED', '请完整核对所有未完成通知。', 409)
        for plan in plans:
            c.text(plan['reason'], '通知后续说明', 500)
            c.text(plan['responsible'], '通知后续责任', 500)
    elif action == 'confirm':
        if not value['can_confirm'] or value['blockers']:
            c.fail('CLOSURE_STALE', '建议已失效或条件不足，请重新现场复核并提交。', 409)
        if payload['checked_evidence'] is not True or payload['checked_unresolved'] is not True:
            c.fail('CHECK_REQUIRED', '请分别核对现场依据及未完成通知后续责任。')
    elif action == 'withdraw':
        if not value['can_withdraw']:
            c.fail('WITHDRAW_BLOCKED', '当前没有可撤回的结束建议。', 409)
    elif action == 'reopen':
        if value['state'] != 'closed':
            c.fail('REOPEN_BLOCKED', '只有已结束跟踪可以重新打开。', 409)
        c.text(payload['responsible'], '后续责任', 500)
        c.text(payload['source'], '重新打开依据', 500)
        future(payload['next_review_at'], instant)
        con.execute('UPDATE conflict_tracking SET responsible=?,next_review_at=? WHERE id=?', (payload['responsible'], payload['next_review_at'], tracking['id']))
    con.execute('UPDATE conflict_tracking SET version=version+1 WHERE id=?', (tracking['id'],))
    updated = con.execute('SELECT * FROM conflict_tracking WHERE id=?', (tracking['id'],)).fetchone()
    frozen = basis_for(con, observation, updated)
    # Confirmation retains the submitted responsibility and per-notification plans in its snapshot.
    if action == 'confirm':
        payload = payload | {'proposal': value['history'][0]['payload']}
    con.execute('INSERT INTO conflict_tracking_actions(tracking_id,version,action,payload_json,basis_json,recorded_at,request_id) VALUES(?,?,?,?,?,?,?)',
                (tracking['id'], value['version'] + 1, action, json.dumps(payload, ensure_ascii=False), json.dumps(frozen, ensure_ascii=False), instant, request_id))
