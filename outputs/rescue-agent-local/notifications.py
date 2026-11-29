"""Deterministic in-process notification exercises. No outbound transport."""
import json

import conflict as c
import reminders as r

SCENARIOS = {'delivered': ('delivered', 'delivered'), 'failed': ('failed', 'failed'),
             'unknown_delivered': ('unknown', 'delivered'), 'unknown_failed': ('unknown', 'failed')}
LABELS = {'ready': '待模拟尝试', 'delivered': '模拟送达（尚无收到反馈）',
          'failed': '模拟失败，可人工重试', 'unknown': '模拟结果未知，请先查回执'}


def current_draft(con, observation, version, instant):
    if type(version) is not int:
        c.fail('INVALID_VERSION', '需要有效草稿版本。')
    draft = con.execute('SELECT * FROM conflict_drafts WHERE observation_id=? AND area_id=?',
                        (observation['id'], c.AREA['id'])).fetchone()
    if not draft or draft['version'] != version:
        c.fail('DRAFT_VERSION_CONFLICT', '草稿已变化，请重新读取并审阅。', 409)
    snapshot = json.loads(draft['snapshot_json'])
    r.eligibility(con, observation, instant)
    if (snapshot['basis'] != r.reminder_basis(con, observation) or snapshot['status'] != 'reviewed'
            or not snapshot['review'] or snapshot['review']['content_hash'] != c.digest(snapshot['content'])):
        c.fail('CURRENT_REVIEW_REQUIRED', '需要依据有效、正文一致的当前人工审阅。', 409)
    return draft, snapshot


def notifications_for(con, observation):
    values = []
    for row in con.execute('SELECT * FROM conflict_notifications WHERE observation_id=? ORDER BY id DESC', (observation['id'],)):
        value = dict(row)
        value['snapshot'] = json.loads(value.pop('snapshot_json'))
        draft = con.execute('SELECT version,snapshot_json FROM conflict_drafts WHERE id=?', (row['draft_id'],)).fetchone()
        value['basis_stale'] = (not draft or draft['version'] != row['draft_version']
            or value['snapshot']['draft']['basis'] != r.reminder_basis(con, observation))
        value['time_stale'] = c.evaluate(c.facts_for(con, observation), c.now())['outcome'] != 'suggest_reminder'
        value['label'] = LABELS[row['status']]
        value['simulated'] = True
        from received_feedback import feedback_for
        value['received_feedback'] = feedback_for(con, row['id'])
        value['received_confirmed'] = any(item['void'] is None for item in value['received_feedback'])
        value['received_label'] = '人工登记模拟收到（不代表风险解除）' if value['received_confirmed'] else '尚无有效人工收到反馈'
        if value['received_confirmed'] and row['status'] == 'delivered':
            value['label'] = '模拟送达（已有人工收到反馈）'
        attempts = []
        for attempt in con.execute('SELECT * FROM conflict_notification_attempts WHERE notification_id=? ORDER BY id DESC', (row['id'],)):
            item = dict(attempt)
            item['operator'] = json.loads(item.pop('payload_json'))
            item['resolution'] = json.loads(item.pop('resolution_json') or 'null')
            item['label'] = LABELS[item['final_status'] or item['initial_status']]
            attempts.append(item)
        value['attempts'] = attempts
        values.append(value)
    return values


def change(con, observation, action, payload, request_id):
    fields = {'confirm_notification': {'expected_draft_version', 'checked'},
              'attempt_notification': {'notification_id', 'expected_notification_version', 'scenario', 'checked'},
              'resolve_notification': {'notification_id', 'expected_notification_version'}}
    if set(payload) != {'expected_version', 'actor', 'note'} | fields[action]:
        c.fail('INVALID_FIELDS', '模拟通知操作字段有误。')
    actor, note = c.text(payload['actor'], '操作人', 100), c.text(payload['note'], '说明', 500)
    instant = c.now()
    if action != 'resolve_notification' and payload['checked'] is not True:
        c.fail('CONFIRMATION_REQUIRED', '请核对本次已审阅正文与演示收件人。')
    if action == 'confirm_notification':
        draft, snapshot = current_draft(con, observation, payload['expected_draft_version'], instant)
        if con.execute('SELECT id FROM conflict_notifications WHERE draft_id=? AND draft_version=?',
                       (draft['id'], draft['version'])).fetchone():
            c.fail('NOTIFICATION_EXISTS', '此草稿版本已有模拟通知，请查看原记录。', 409)
        frozen = {'draft': snapshot, 'actor': actor, 'note': note, 'confirmed_at': instant,
                  'request_id': request_id, 'simulated': True, 'real_notification_sent': False}
        con.execute('INSERT INTO conflict_notifications(observation_id,draft_id,draft_version,version,status,snapshot_json) VALUES(?,?,?,1,?,?)',
                    (observation['id'], draft['id'], draft['version'], 'ready', json.dumps(frozen, ensure_ascii=False)))
        return
    nid, version = payload['notification_id'], payload['expected_notification_version']
    if type(nid) is not int or nid < 1 or type(version) is not int or version < 1:
        c.fail('INVALID_VERSION', '需要有效的模拟通知编号和版本。')
    notification = con.execute('SELECT * FROM conflict_notifications WHERE id=? AND observation_id=?',
                               (nid, observation['id'])).fetchone()
    if not notification:
        c.fail('NOT_FOUND', '此观测没有该模拟通知。', 404)
    if notification['version'] != version:
        c.fail('NOTIFICATION_VERSION_CONFLICT', '模拟通知已变化，请重新读取。', 409)
    if action == 'attempt_notification':
        draft, snapshot = current_draft(con, observation, notification['draft_version'], instant)
        if draft['id'] != notification['draft_id'] or c.digest(snapshot) != c.digest(json.loads(notification['snapshot_json'])['draft']):
            c.fail('NOTIFICATION_STALE', '模拟通知快照已过时，需要基于当前审阅重新确认。', 409)
        if notification['status'] not in ('ready', 'failed'):
            c.fail('ATTEMPT_NOT_ALLOWED', '已模拟送达不能重复尝试；结果未知时必须先核对原回执。', 409)
        scenario = payload['scenario']
        if not isinstance(scenario, str) or scenario not in SCENARIOS:
            c.fail('INVALID_SCENARIO', '需要支持的本地模拟场景。')
        initial, _ = SCENARIOS[scenario]
        number = con.execute('SELECT COUNT(*) FROM conflict_notification_attempts WHERE notification_id=?', (nid,)).fetchone()[0] + 1
        con.execute('INSERT INTO conflict_notification_attempts(notification_id,attempt_number,scenario,initial_status,payload_json,request_id,recorded_at) VALUES(?,?,?,?,?,?,?)',
                    (nid, number, scenario, initial, json.dumps({'actor': actor, 'note': note, 'checked': True}, ensure_ascii=False), request_id, instant))
        status = initial
    else:
        # Historical receipt reconciliation remains allowed after facts expire; it sends nothing.
        if notification['status'] != 'unknown':
            c.fail('RESOLUTION_NOT_ALLOWED', '只有模拟结果未知的尝试需要核对回执。', 409)
        attempt = con.execute('SELECT * FROM conflict_notification_attempts WHERE notification_id=? ORDER BY id DESC LIMIT 1', (nid,)).fetchone()
        status = SCENARIOS[attempt['scenario']][1]
        con.execute('UPDATE conflict_notification_attempts SET final_status=?,resolution_json=? WHERE id=?',
                    (status, json.dumps({'actor': actor, 'note': note, 'recorded_at': instant, 'request_id': request_id}, ensure_ascii=False), attempt['id']))
    con.execute('UPDATE conflict_notifications SET version=version+1,status=? WHERE id=?', (status, nid))
