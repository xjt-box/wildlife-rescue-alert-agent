"""Offline rescue skill routing and host-owned claims; no model or network client."""
import argparse
import json
import re
import time

import rescue_tools as tools
from storage import ApiError, now

VERSION = 'rescue-scripted-dialog-v1.3'
PROMPT_VERSION = 'rescue-claim-selection-v1'
SKILLS = {
    'S01': {'name': '救护进度', 'purpose': '说明任务记录与依据',
            'triggers': ['进度', '进展', '接单', '到场', '到现场', '任务完成', '处理情况', '任务还有效', '任务依据',
                         '派出', '队伍到了'],
            'tools': ['get_event_facts', 'get_rescue_progress']},
    'S02': {'name': '动物去向与协调状态', 'purpose': '解释交接及结案、撤回、重新处理记录',
            'triggers': ['去向', '去哪', '移交', '交接', '接收', '送走', '退回', '救护站', '结案', '重新处理', '重开', '撤回审阅'],
            'tools': ['get_event_facts', 'get_handover_destination']},
    'S03': {'name': '待核实事项', 'purpose': '说明基础核实缺项与记录状态',
            'triggers': ['待核实', '缺什么', '缺哪些', '还缺', '需要核实', '凭证缺口', '当前事实'],
            'tools': ['get_event_facts', 'get_rescue_progress', 'get_handover_destination']},
}
for _skill in SKILLS.values():
    _skill.update(version='0.1', organization='local_demo', role='demo_duty_reader',
                  dependencies=['host_scope', 'synthetic_validation', 'readonly_projection'],
                  failure='stop_and_offer_manual_view', unmatched='needs_human')
SKILLS['S02']['version'] = '0.3'
SKILLS['S01']['version'] = '0.3'
SKILLS['S03']['version'] = '0.2'

BOUNDARY = '本地脚本模拟，非模型生成。只解释本地合成记录；任务完成不代表康复，交接记录不保证当前所在地。业务操作须人工处理。'
URGENT = '优先确保人员安全，并联系当地应急或专业处置人员；系统未代为呼叫。'
TASK_LABELS = {'draft': '任务草稿，尚未确认安排', 'pending_acceptance': '已人工确认安排，待接单',
               'accepted': '已接单，尚无到场记录', 'on_site': '已登记到场', 'completed': '现场任务已完成',
               'rejected': '已拒绝接单', 'cancelled': '任务已取消', 'cancellation_pending': '等待停止确认'}
FACT_LABELS = {'location_label': '地点', 'observed_at': '观察时间', 'animal_description': '动物描述',
               'quantity': '数量', 'personnel_risk': '人员安全情况'}


def route(message, object_id):
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 1000:
        return [], 'INVALID_MESSAGE', '请输入一至一千字的问题。'
    if any(w in message for w in ('正在追人', '有人受伤', '人员受伤', '正在威胁', '紧急危险')):
        return [], 'URGENT_HUMAN_ATTENTION', URGENT
    if any(value != object_id for value in re.findall(r'[EO]\d{6,}', message)):
        return [], 'SCOPE_MISMATCH', '请先通过选择器切换到要查看的事件或观测。'
    if any(w in message for w in ('帮我派', '直接派', '派遣', '发送通知', '帮我发通知', '帮我确认接收', '直接确认接收',
                                  '帮我移交', '替我移交', '直接移交', '帮我结案', '直接结案', '帮我重开', '修改事实',
                                  '帮我重新处理', '直接重新处理', '帮我撤回', '直接撤回', '替我结案',
                                  '帮我确认', '直接确认', '替我确认', '确认一下', '请确认')):
        return [], 'MANUAL_ACTION_REQUIRED', '此入口只能读取解释，请回原业务阶段人工核对和操作。'
    if any(w in message for w in ('开药', '用药', '诊断', '法规', '确定物种', '风险解除', '预警进度')):
        return [], 'OUT_OF_SCOPE', '本入口只解释当前救护事件；专业结论请咨询专业人员，预警请另选观测。'
    chosen = [sid for sid, skill in SKILLS.items() if any(w in message for w in skill['triggers'])]
    if not chosen:
        return [], 'INTENT_UNMATCHED', '请明确要查看救护进度、动物去向或待核实事项。'
    return chosen, None, None


def citation_key(ref):
    return '/'.join(ref[k] for k in ('request_id', 'domain', 'object_id', 'tool_result_id', 'citation_id'))


def catalogue(results):
    claims = []

    def add(result, code, text, record_id=None, *, record_ids=None):
        refs = [r for r in result['citations'] if r['record_kind'] == 'event'
                or (r['record_id'] in record_ids if record_ids is not None else record_id is None or r['record_id'] == record_id)]
        claims.append({'id': code, 'text': text, 'citations': [citation_key(r) for r in refs]})

    for name, result in results.items():
        data = result['data']
        if name == 'get_event_facts':
            fact = data['fact_summary']
            missing = '、'.join(FACT_LABELS[k] for k in fact['missing_fields'])
            add(result, 'facts_missing', '基础事实待核实：' + (missing or '当前未列出缺项，核实标记不等于专业验真') + '。')
            quantity = str(fact['quantity']) if fact['quantity'] is not None else '未知'
            add(result, 'facts_times', '数量：' + quantity + ('（已勾选核实）' if fact['quantity_verified'] else '（尚未核实）')
                + '；观察时间：' + (fact['observed_at'] or '未知') + '；最新核实保存时间：'
                + (fact['latest_review_recorded_at'] or '暂无核实记录') + '。')
            risk = {'unknown': '人员安全情况未知，需人工核实。',
                    'no_injury_reported': '资料记录暂无人员受伤报告，不表示现场安全。',
                    'possible_danger': '资料记录可能有人身危险。' + URGENT}[fact['personnel_risk']]
            add(result, 'facts_risk', risk)
        elif name == 'get_rescue_progress':
            if not data['tasks']:
                add(result, 'tasks_missing', '本次读取未见本事件任务记录，不能推断现实中未安排救护。')
            for task in data['tasks']:
                text = task['task_id'] + '：' + TASK_LABELS[task['status']] + '；'
                text += '事件依据已过时，请人工重新核对。' if task['facts_stale'] else '事件依据版本一致，不构成继续操作许可。'
                text += '最近动作发生时间：' + (task['last_happened_at'] or '未知') + '；动作保存时间：' + (task['last_action_recorded_at'] or '未知') + '。任务完成不代表康复或交接。'
                add(result, 'task_' + task['task_id'], text, task['record_id'])
        else:
            state = data['coordination_summary']
            current = next((c for c in data['closures'] if c['record_id'] == state['current_record_id']), None)
            if current:
                text = '当前协调状态：' + ('本地已人工协调结案' if state['status'] == 'closed' else '待人工确认，尚未协调结案')
                text += '；当前记录 ' + current['closure_id'] + ' v' + str(current['version']) + '。'
                text += '当前记录依据已变化，须人工重新核对；登记状态不会因此自动重开。' if state['current_basis_stale'] else '当前记录依据版本一致，不构成操作许可。'
            else:
                text = '当前协调状态：未协调结案；本次读取未见仍待确认或已确认的当前记录。'
            text += '共' + str(state['record_count']) + '条结案记录；撤回、重新处理及过去的确认时间只作历史，协调状态不等于健康结论。'
            add(result, 'coordination_current', text, record_ids=[current['record_id']] if current else [c['record_id'] for c in data['closures']])
            if not data['handovers']:
                add(result, 'handovers_missing', '本次读取未见本事件交接记录，动物当前去向未知。')
            for handover in data['handovers']:
                prefix = handover['handover_id'] + '：'
                if handover['status'] == 'pending':
                    text = '交接待确认，计划去向为' + (handover['institution_alias'] or '未知机构') + '，尚无人工确认接收记录。'
                elif handover['status'] == 'confirmed':
                    text = '本地有人工确认接收记录，记录机构为' + (handover['institution_alias'] or '未知机构') + '；不代表外部验真或动物当前仍在该处。'
                else:
                    text = '交接记录已作废，仅保留历史，不能据此判断动物已退回；当前去向未知。'
                stale = []
                if handover['facts_stale']:
                    stale.append('事件依据已过时')
                if handover['task_basis_stale']:
                    stale.append('任务依据已过时')
                text += ('；'.join(stale) + '，按历史资料查阅。') if stale else '依据版本一致，不代表凭证验真。'
                text += '记录数量：' + (str(handover['quantity']) if handover['quantity'] is not None else '未知')
                text += '；填写的接收时间：' + (handover['received_at'] or '未知') + '；系统确认时间：' + (handover['confirmed_at'] or '尚未确认') + '。'
                add(result, 'handover_' + handover['handover_id'], prefix + text, handover['record_id'])
            if not data['closures']:
                add(result, 'closures_missing', '本次读取未见协调结案记录，不能据此推断结案许可或动物康复。')
            for closure in data['closures']:
                labels = {'pending': '已提交审阅，待人工确认，尚未协调结案', 'confirmed': '已人工协调结案',
                          'withdrawn': '审阅已撤回，该记录不构成当前结案', 'reopened': '已重新处理，该记录不再表示当前已结案'}
                branch = {'not_found':'现场未找到', 'no_rescue_needed':'专业意见无需救护', 'transferred':'已移交'}[closure['branch']]
                role = '当前记录' if closure['record_id'] == state['current_record_id'] else '历史记录'
                stale = '；记录依据已变化' if closure['basis_stale'] else ''
                text = closure['closure_id'] + '：' + labels[closure['status']] + '；' + role + ' v' + str(closure['version'])
                text += '；分支：' + branch + '；关联任务 ' + closure['task_id'] + stale + '，协调状态不等于健康结论。'
                add(result, 'closure_' + closure['closure_id'], text, closure['record_id'])
    return claims


def mock_transport(context):
    missing = [name for name in context['allowed_tools'] if name not in context['completed_tools']]
    if missing:
        return {'type': 'tool_calls', 'calls': [{'name': name, 'arguments': {}} for name in missing]}
    return {'type': 'final', 'claim_ids': [claim['id'] for claim in context['claim_catalogue']]}


def run(scope, message, transport=mock_transport, disabled_skills=(), clock=time.monotonic, *, tool_provider=None):
    provider = tools if tool_provider is None else tool_provider
    started = clock()
    trace, results, selected = [], {}, []
    rounds = attempts = result_bytes = 0
    base = {'mode': 'scripted_mock', 'model_connected': False, 'external_allowed': False,
            'model_identity': None, 'content_verified': False, 'version': VERSION, 'prompt_version': PROMPT_VERSION,
            'request_id': scope.request_id if isinstance(scope, provider.Scope) else None,
            'domain': 'rescue', 'object_id': scope.object_id if isinstance(scope, provider.Scope) else None}

    def finish(status, answer, error=None, claims=()):
        return base | {'status': status, 'answer': answer, 'error_code': error,
                       'skills': [{'id': sid, 'version': SKILLS[sid]['version']} for sid in selected],
                       'claim_citations': list(claims), 'trace': trace, 'tool_results': list(results.values()),
                       'tool_attempts': attempts, 'rounds': rounds, 'tool_result_bytes': result_bytes,
                       'basis': scope.basis if isinstance(scope, provider.Scope) else None,
                       'generated_at': now(), 'boundary': BOUNDARY}

    def budget():
        if clock() - started >= 20:
            provider.fail('BUDGET_EXCEEDED')

    _, early_error, notice = route(message, base['object_id'])
    if early_error == 'URGENT_HUMAN_ATTENTION':
        trace.append({'event': 'urgent_notice', 'error_code': early_error})
        return finish('needs_human', notice, early_error)
    if not isinstance(scope, provider.Scope):
        return finish('needs_human', '请先选择救护事件。', 'SCOPE_REQUIRED')
    selected, error, notice = route(message, scope.object_id)
    trace.append({'event': 'route', 'message_sha256': provider.fingerprint(message if isinstance(message, str) else type(message).__name__),
                  'skills': selected, 'matched_triggers': {sid: [w for w in SKILLS[sid]['triggers'] if w in message] for sid in selected}, 'error_code': error})
    if error:
        return finish('needs_human', notice, error)
    if set(selected) & set(disabled_skills):
        return finish('needs_human', '对应业务技能已停用，请人工查阅。', 'SKILL_DISABLED')
    allowed = list(dict.fromkeys(name for sid in selected for name in SKILLS[sid]['tools']))
    try:
        provider.validate_current(scope)
        for rounds in range(1, 4):
            budget()
            context = {'request_id': scope.request_id, 'object_id': scope.object_id, 'mode': 'scripted_mock',
                       'prompt_version': PROMPT_VERSION, 'allowed_tools': allowed, 'completed_tools': list(results),
                       'tool_results': list(results.values()), 'claim_catalogue': catalogue(results)}
            response = transport(json.loads(json.dumps(context)))
            budget()
            if len(json.dumps(response, ensure_ascii=False).encode()) > 16000:
                provider.fail('BUDGET_EXCEEDED')
            if type(response) is not dict:
                provider.fail('RESPONSE_INVALID')
            trace.append({'event': 'script_reply', 'round': rounds, 'sha256': provider.fingerprint(response)})
            if response.get('type') == 'tool_calls':
                if set(response) != {'type', 'calls'} or type(response['calls']) is not list or not response['calls']:
                    provider.fail('RESPONSE_INVALID')
                for call in response['calls']:
                    attempts += 1
                    if attempts > 5:
                        provider.fail('BUDGET_EXCEEDED')
                    if type(call) is not dict or set(call) != {'name', 'arguments'}:
                        provider.fail('TOOL_REJECTED')
                    name = call['name']
                    if type(name) is not str or name not in allowed or type(call['arguments']) is not dict or call['arguments']:
                        provider.fail('TOOL_REJECTED')
                    provider.validate_current(scope)
                    cached = name in results
                    rid = results[name]['tool_result_id'] if cached else 'T' + str(attempts)
                    value = results[name] if cached else provider.invoke_tool(scope, name, {}, rid)
                    if (value['request_id'] != scope.request_id or value['domain'] != 'rescue'
                            or value['object_id'] != scope.object_id or value['basis'] != scope.basis
                            or value['tool_result_id'] != rid
                            or any(ref['request_id'] != scope.request_id or ref['domain'] != 'rescue'
                                   or ref['object_id'] != scope.object_id or ref['tool_result_id'] != rid for ref in value['citations'])):
                        provider.fail('CITATION_INVALID')
                    result_bytes += len(json.dumps(value, ensure_ascii=False).encode())
                    if result_bytes > 32000:
                        provider.fail('BUDGET_EXCEEDED')
                    results[name] = value
                    trace.append({'event': 'tool', 'round': rounds, 'name': name, 'arguments': {}, 'cached': cached,
                                  'result_sha256': provider.fingerprint(value), 'tool_result_id': rid, 'basis': value['basis']})
                    budget()
            elif response.get('type') == 'final':
                claims, ids = catalogue(results), response.get('claim_ids')
                if set(response) != {'type', 'claim_ids'} or type(ids) is not list or any(type(v) is not str for v in ids):
                    provider.fail('RESPONSE_INVALID')
                if set(results) != set(allowed):
                    provider.fail('RESULT_INCOMPLETE')
                if len(ids) != len(set(ids)) or set(ids) != {claim['id'] for claim in claims}:
                    provider.fail('CLAIM_INVALID')
                refs = {citation_key(ref) for value in results.values() for ref in value['citations']}
                if any(not claim['citations'] or any(ref not in refs for ref in claim['citations']) for claim in claims):
                    provider.fail('CITATION_INVALID')
                provider.validate_current(scope)
                answer = '\n'.join(claim['text'] for claim in claims)
                if not 1 <= len(answer) <= 2000:
                    provider.fail('BUDGET_EXCEEDED')
                budget()
                trace.append({'event': 'final', 'claim_ids': ids, 'answer_sha256': provider.fingerprint(answer)})
                return finish('advisory', answer, claims=claims)
            else:
                provider.fail('RESPONSE_INVALID')
        provider.fail('BUDGET_EXCEEDED')
    except ApiError as exc:
        trace.append({'event': 'failure', 'error_code': exc.code})
        return finish('needs_human', '本次读取或校验未完成，请重新读取或人工查阅。', exc.code)
    except Exception:
        trace.append({'event': 'failure', 'error_code': 'SCRIPT_FAILED'})
        return finish('needs_human', '本地脚本执行失败，请重新请求或人工查阅。', 'SCRIPT_FAILED')


def demo():
    pack = tools.create_fixture()
    with tools.readonly(pack['database']) as con:
        before = tools.database_digest(con)
    answers = []
    for scene in pack['scenarios']:
        for index, message in enumerate(('救护进度如何？', '动物移交到哪里了？', '还缺哪些待核实事项？'), 1):
            scope = tools.bind_scope(pack['database'], scene['event_id'], 'DIALOG36_' + scene['id'] + '_' + str(index))
            answers.append({'scene': scene['id'], 'message': message, 'response': run(scope, message)})
    with tools.readonly(pack['database']) as con:
        after = tools.database_digest(con)
    return pack | {'version': VERSION, 'fixture_creation_writes': True, 'query_rows_unchanged': before == after,
                   'before_digest': before, 'after_digest': after, 'real_model_requests': 0, 'dialogs': answers}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description='Run 24 synthetic rescue scripted dialogs; no model requests')
    p.add_argument('command', choices=['demo'])
    p.parse_args()
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
