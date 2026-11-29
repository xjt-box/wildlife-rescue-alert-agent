"""Deterministic, cited, read-only explanations for one synthetic observation."""
import conflict as c

QUESTIONS = {'progress': '当前进度', 'closure': '为什么不能结束', 'evidence': '依据与责任'}


def explain(con, public_id, question):
    if not isinstance(question, str) or question not in QUESTIONS:
        c.fail('INVALID_QUESTION', '请选择当前进度、结束条件或依据与责任。')
    d = c.detail(con, public_id)
    t = d['tracking']
    citations = []
    lines = []

    def cite(kind, record_id, version, instant, source, view):
        ref = 'R' + str(len(citations) + 1)
        citations.append({'ref': ref, 'kind': kind, 'record_id': record_id, 'version': version,
                          'recorded_at': instant, 'source': source, 'view': view})
        return ref

    original = cite('原始观测', d['public_id'], 1, d['recorded_at'], d['original']['source_record_id'], 'review')
    if d['reviews']:
        r = d['reviews'][0]
        cite('最新事实核实', r['id'], r['record_version'], r['recorded_at'], r['payload']['source'], 'review')
    if d['evaluations']:
        e = d['evaluations'][0]
        cite('规则评估', e['id'], e['record_version'], e['result']['evaluated_at'], e['result']['rule_version'], 'evaluate')
    for draft in d['reminders']:
        cite('提醒草稿', draft['id'], draft['version'], draft['snapshot']['recorded_at'], draft['snapshot']['origin'], 'reminder')
    for n in d['notifications']:
        cite('逻辑模拟通知', n['id'], n['version'], n['snapshot']['confirmed_at'], n['snapshot']['request_id'], 'notify')
        for f in n['received_feedback']:
            cite('收到反馈（已作废）' if f['void'] else '收到反馈', f['id'], n['version'], f['recorded_at'], f['payload']['source'], 'feedback')
    if t:
        cite('演示跟踪', t['id'], t['version'], t['created_at'], t['initial']['reason'], 'field')
        if t['reviews']:
            r = t['reviews'][0]
            cite('最新现场复核', r['id'], r['version'], r['recorded_at'], r['payload']['source'], 'field')
        for h in t['closure']['history'][:1]:
            cite('最新结束操作', h['id'], h['version'], h['recorded_at'], h['request_id'], 'closure')
    urgent = d['facts']['personnel_threat'] == 'reported_ongoing_danger' or bool(t and t['latest_urgent'])
    if urgent:
        lines.append('存在当前紧急危险线索，请优先联系现场责任人员；系统未呼叫或派遣。')
    if question == 'progress':
        lines.append('观测 ' + public_id + '，当前资料 v' + str(d['record_version']) + '；原始来源见 ' + original + '。')
        lines.append('事实核实：' + ('已有有来源核实记录。' if d['reviews'] else '尚无核实记录，不能把原话当已核实事实。'))
        if d['evaluations']:
            e = d['evaluations'][0]
            lines.append('最近规则评估：' + e['result']['label'] + ('；依据或时间已过时，需重新核对。' if e['basis_stale'] or e['time_stale'] else '；仅代表评估时点。'))
        else:
            lines.append('尚无规则评估。')
        lines.append('逻辑模拟通知 ' + str(len(d['notifications'])) + ' 份；有效人工收到反馈 ' + str(sum(n['received_confirmed'] for n in d['notifications'])) + ' 份。')
        lines.append('跟踪状态：' + (t['status_label'] if t else '尚未建立演示跟踪') + '。')
    elif question == 'closure':
        if not t:
            lines.append('尚未建立演示跟踪；至少一份人工确认的逻辑模拟通知并核对范围、责任和期限后，才可建立。')
        else:
            cl = t['closure']
            if cl['state'] == 'closed':
                lines.append('本次演示跟踪已结束，现场记录需先有据重新打开才能追加；原结束历史保留。')
                if cl['evidence_changed_after_close']:
                    lines.append('结束后关联证据已变化；需要人工核对后补资料和新线索，不自动重开。')
            elif cl['can_confirm']:
                lines.append('已有待确认建议，尚未结束；需人工重新核对来源、覆盖及未完成通知责任，并在最晚确认时点前单独确认。')
                lines.append('最晚确认时点：' + cl['history'][0]['payload']['confirm_by'] + '。')
            else:
                lines.extend(cl['blockers'])
                if t['area_stale']:
                    lines.append('跟踪原区域范围已变化，需处理范围更正，不能沿用原覆盖。')
                if cl['changed_fields']:
                    lines.append('原结束建议的关联依据已变化，不能继续确认，需重新核对。')
                if cl['expired']:
                    lines.append('已到最晚确认时点，原建议不能确认。')
                if cl['can_submit']:
                    lines.append('当前记录满足提交的基础条件，仍需人工说明结束理由、后续责任、未完成通知及最晚确认时点；尚未提交或结束。')
            for n in cl['unresolved_notifications']:
                lines.append('未完成通知 #' + str(n['id']) + '：' + n['label'] + '；' + n['received_label'] + '，结束建议需逐条说明后续责任。')
    else:
        lines.append('资料来自本观测的原始来源与后续人工记录，引用列出编号、版本、保存时点；来源内容与人员身份未独立验真。')
        lines.append('当前规则：' + c.RULE + '；当前演示区域：' + c.AREA['id'] + ' v' + str(c.AREA['record_version']) + '。')
        lines.append('当前跟踪责任：' + (t['responsible'] if t else '未知，尚未建立跟踪') + '。')
        if t:
            lines.append('约定下次复核：' + t['next_review_at'] + ('；已到期，仅提示复核。' if t['overdue'] and t['status'] != 'closed' else '；需结合当前状态人工核对。'))
            latest = t['closure']['history'][:1]
            if latest:
                p = latest[0]['payload']
                proposal = p.get('proposal', p if latest[0]['action'] == 'submit' else None)
                if proposal:
                    lines.append('最近结束操作记录的后续责任：' + proposal['responsible'] + '；不代替当前跟踪责任。')
                    for plan in proposal['unresolved']:
                        lines.append('通知 #' + str(plan['notification_id']) + ' 后续：' + plan['reason'] + '；责任：' + plan['responsible'] + '。')
    return {'schema_version': 'conflict-explanation-v1', 'origin': 'local_rules', 'model_connected': False,
            'read_only': True, 'public_id': public_id, 'question': question, 'title': QUESTIONS[question],
            'generated_at': c.now(), 'observation_version': d['record_version'], 'urgent': urgent,
            'lines': lines, 'citations': citations,
            'boundary': '本地规则整理，非模型生成。收到反馈不代表现场安全；结束仅指本次演示跟踪，不发送解除通知。'}
