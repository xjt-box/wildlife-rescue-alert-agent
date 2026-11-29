"""Local template drafts and human review records. No delivery capability."""
import json

import conflict as c

RECIPIENT = {'id': 'DEMO-CONTACT-01', 'name': '演示村值班岗（合成）', 'record_version': 1, 'active': True}
TEMPLATE = 'local-reminder-v1'


def reminder_basis(con, observation):
    return c.digest({'screening_basis': c.basis(con, observation), 'recipient': RECIPIENT, 'template': TEMPLATE})


def eligibility(con, observation, instant):
    result = c.evaluate(c.facts_for(con, observation), instant)
    if result['outcome'] != 'suggest_reminder' or not RECIPIENT['active']:
        c.fail('DRAFT_NOT_ALLOWED', '当前资料不能制作或审阅常规提醒，请返回核实与评估。', 409)
    return result


def drafts_for(con, observation):
    values = []
    for row in con.execute('SELECT * FROM conflict_drafts WHERE observation_id=? ORDER BY id', (observation['id'],)):
        snapshot = json.loads(row['snapshot_json'])
        stale = snapshot['basis'] != reminder_basis(con, observation)
        instant = c.now()
        time_stale = c.evaluate(c.facts_for(con, observation), instant)['outcome'] != 'suggest_reminder'
        history = []
        for item in con.execute('SELECT * FROM conflict_draft_history WHERE draft_id=? ORDER BY id DESC', (row['id'],)):
            value = dict(item)
            value['snapshot'] = json.loads(value.pop('snapshot_json'))
            history.append(value)
        values.append({'id': row['id'], 'version': row['version'], 'snapshot': snapshot,
                       'basis_stale': stale, 'time_stale': time_stale, 'history': history,
                       'review_current': snapshot['status'] == 'reviewed' and not stale and not time_stale,
                       'notice_created': False})
    return values


def change(con, observation, action, payload, request_id):
    common = {'expected_version', 'expected_draft_version'}
    fields = {'draft': {'evaluation_id'}, 'revise_draft': {'content', 'editor', 'reason'},
              'review_draft': {'reviewer', 'note', 'checked_facts', 'checked_content'}}
    if set(payload) != common | fields[action]:
        c.fail('INVALID_FIELDS', '草稿操作字段有误。')
    expected = payload['expected_draft_version']
    if type(expected) is not int or expected < 0:
        c.fail('INVALID_VERSION', '需要有效的草稿版本。')
    draft = con.execute('SELECT * FROM conflict_drafts WHERE observation_id=? AND area_id=?',
                        (observation['id'], c.AREA['id'])).fetchone()
    if expected != (draft['version'] if draft else 0):
        c.fail('DRAFT_VERSION_CONFLICT', '草稿已变化，请重新读取后核对。', 409)
    instant = c.now()
    result = eligibility(con, observation, instant)
    basis = reminder_basis(con, observation)
    if action == 'draft':
        evaluation_id = payload['evaluation_id']
        if type(evaluation_id) is not int:
            c.fail('INVALID_FIELD', '需要评估编号。')
        evaluation = con.execute('SELECT * FROM conflict_evaluations WHERE observation_id=? ORDER BY id DESC LIMIT 1',
                                 (observation['id'],)).fetchone()
        if (not evaluation or evaluation['id'] != evaluation_id or evaluation['basis'] != c.basis(con, observation)
                or json.loads(evaluation['result_json'])['outcome'] != 'suggest_reminder'):
            c.fail('EVALUATION_REQUIRED', '需要当前观测最新且依据一致的建议提醒评估。', 409)
        if draft and json.loads(draft['snapshot_json'])['basis'] == basis:
            c.fail('DRAFT_EXISTS', '已有当前草稿，请修改或审阅，不能重复生成。', 409)
        facts = c.facts_for(con, observation)
        content = (f'【合成提醒草稿，未发布】{c.AREA["name"]}附近有已人工核实的野猪观测。'
                   f'观察时间：{facts["observed_at"]}；合成距离约{result["distance_m"]:.2f}米。'
                   '请演示值班岗核对现场情况并按职责处理。本记录不代表已通知或现场安全。')
        snapshot = {'status': 'draft', 'basis': basis, 'facts': facts, 'evaluation_id': evaluation_id,
                    'screening': result, 'recipient': dict(RECIPIENT), 'area': dict(c.AREA), 'rule': c.RULE,
                    'template': TEMPLATE, 'content': content, 'origin': 'local_template', 'review': None}
    else:
        if not draft:
            c.fail('DRAFT_REQUIRED', '请先生成草稿。', 409)
        snapshot = json.loads(draft['snapshot_json'])
        if snapshot['basis'] != basis:
            c.fail('DRAFT_STALE', '草稿依据已变化，请重新评估并重建草稿。', 409)
        if action == 'revise_draft':
            snapshot.update(content=c.text(payload['content'], '提醒正文', 2000), status='draft', review=None,
                            origin='human_edited', editor=c.text(payload['editor'], '修改人', 100),
                            edit_reason=c.text(payload['reason'], '修改说明', 500))
        else:
            if snapshot['status'] == 'reviewed':
                c.fail('ALREADY_REVIEWED', '当前版本已有审阅记录。', 409)
            if payload['checked_facts'] is not True or payload['checked_content'] is not True:
                c.fail('REVIEW_CHECK_REQUIRED', '请独立核对资料与收件人以及草稿正文。')
            snapshot.update(status='reviewed', review={
                'reviewer': c.text(payload['reviewer'], '审阅人', 100),
                'note': c.text(payload['note'], '审阅说明', 500), 'recorded_at': instant,
                'content_hash': c.digest(snapshot['content']), 'basis': basis,
                'checked_facts': True, 'checked_content': True})
    snapshot['recorded_at'] = instant
    snapshot['notice_created'] = False
    encoded = json.dumps(snapshot, ensure_ascii=False)
    if draft:
        draft_id = draft['id']
        con.execute('UPDATE conflict_drafts SET version=?,snapshot_json=? WHERE id=?', (expected + 1, encoded, draft_id))
    else:
        draft_id = con.execute('INSERT INTO conflict_drafts(observation_id,area_id,version,snapshot_json) VALUES(?,?,?,?)',
                               (observation['id'], c.AREA['id'], 1, encoded)).lastrowid
    con.execute('INSERT INTO conflict_draft_history(draft_id,version,action,snapshot_json,request_id,recorded_at) VALUES(?,?,?,?,?,?)',
                (draft_id, expected + 1, action, encoded, request_id, instant))
