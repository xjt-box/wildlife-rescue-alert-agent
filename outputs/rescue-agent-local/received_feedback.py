"""Human-entered synthetic receipt evidence. Does not deliver or resolve risk."""
import json

import conflict as c

METHODS = {'demo_phone', 'demo_worklog', 'demo_verbal'}


def feedback_for(con, notification_id):
    values = []
    for row in con.execute('SELECT * FROM conflict_received_feedback WHERE notification_id=? ORDER BY id DESC', (notification_id,)):
        value = dict(row)
        value['payload'] = json.loads(value.pop('payload_json'))
        value['void'] = json.loads(value.pop('void_json') or 'null')
        values.append(value)
    return values


def change(con, observation, action, payload, request_id):
    common = {'expected_version', 'notification_id', 'expected_notification_version', 'actor', 'checked'}
    fields = {'record_feedback': {'received_at', 'reporter', 'recipient_id', 'method', 'source', 'content'},
              'void_feedback': {'feedback_id', 'reason'}}
    if set(payload) != common | fields[action]:
        c.fail('INVALID_FIELDS', '收到反馈字段有误。')
    if payload['checked'] is not True:
        c.fail('FEEDBACK_CHECK_REQUIRED', '请核对本次收到反馈或作废依据。')
    actor = c.text(payload['actor'], '登记人工作标识', 100)
    nid, version = payload['notification_id'], payload['expected_notification_version']
    if type(nid) is not int or nid < 1 or type(version) is not int or version < 1:
        c.fail('INVALID_VERSION', '需要有效的通知编号和版本。')
    notification = con.execute('SELECT * FROM conflict_notifications WHERE id=? AND observation_id=?', (nid, observation['id'])).fetchone()
    if not notification:
        c.fail('NOT_FOUND', '此观测没有该通知。', 404)
    if notification['version'] != version:
        c.fail('NOTIFICATION_VERSION_CONFLICT', '通知记录已变化，请重新读取。', 409)
    instant = c.now()
    if action == 'record_feedback':
        if notification['status'] != 'delivered':
            c.fail('DELIVERY_REQUIRED', '请先取得模拟送达结果；失败或未知不能代替收到反馈依据。', 409)
        if con.execute('SELECT id FROM conflict_received_feedback WHERE notification_id=? AND void_json IS NULL', (nid,)).fetchone():
            c.fail('FEEDBACK_EXISTS', '已有有效收到反馈，更正前请有据作废原记录。', 409)
        snapshot = json.loads(notification['snapshot_json'])
        recipient = snapshot['draft']['recipient']
        if payload['recipient_id'] != recipient['id']:
            c.fail('RECIPIENT_MISMATCH', '反馈对象必须与该通知的冻结收件人一致。')
        method = payload['method']
        if not isinstance(method, str) or method not in METHODS:
            c.fail('INVALID_METHOD', '请选择支持的演示反馈方式。')
        reporter = c.text(payload['reporter'], '反馈人工作标识', 100)
        source = c.text(payload['source'], '来源引用', 500)
        content = c.text(payload['content'], '反馈内容', 2000)
        attempt = con.execute("SELECT * FROM conflict_notification_attempts WHERE notification_id=? AND (final_status='delivered' OR (final_status IS NULL AND initial_status='delivered')) ORDER BY id DESC LIMIT 1", (nid,)).fetchone()
        if not attempt:
            c.fail('DELIVERY_REQUIRED', '没有可关联的模拟送达尝试。', 409)
        try:
            received = c.timestamp(payload['received_at'])
            if not c.timestamp(attempt['recorded_at']) <= received <= c.timestamp(instant):
                raise ValueError('range')
        except (ValueError, TypeError):
            c.fail('INVALID_FEEDBACK_TIME', '收到时间需带时区，不早于送达尝试且不晚于当前时间。')
        saved = {'received_at': payload['received_at'], 'reporter': reporter, 'actor': actor,
                 'recipient': recipient, 'method': method, 'source': source, 'content': content,
                 'attempt_id': attempt['id'], 'draft_version': notification['draft_version'],
                 'content_hash': c.digest(snapshot['draft']['content']), 'checked': True, 'simulated': True}
        con.execute('INSERT INTO conflict_received_feedback(notification_id,payload_json,recorded_at,request_id) VALUES(?,?,?,?)',
                    (nid, json.dumps(saved, ensure_ascii=False), instant, request_id))
    else:
        fid = payload['feedback_id']
        if type(fid) is not int or fid < 1:
            c.fail('INVALID_FIELD', '需要有效的反馈编号。')
        reason = c.text(payload['reason'], '作废原因', 500)
        feedback = con.execute('SELECT * FROM conflict_received_feedback WHERE id=? AND notification_id=?', (fid, nid)).fetchone()
        if not feedback:
            c.fail('NOT_FOUND', '此通知没有该收到反馈。', 404)
        if feedback['void_json'] is not None:
            c.fail('FEEDBACK_ALREADY_VOID', '该收到反馈已作废。', 409)
        con.execute('UPDATE conflict_received_feedback SET void_json=? WHERE id=?',
                    (json.dumps({'actor': actor, 'reason': reason, 'recorded_at': instant, 'request_id': request_id, 'checked': True}, ensure_ascii=False), fid))
    # Receipt evidence is historical; never refresh observation or delivery state.
    con.execute('UPDATE conflict_notifications SET version=version+1 WHERE id=?', (nid,))
