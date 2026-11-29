"""Offline skill routing and bounded scripted tool loop. No model or network client."""
import argparse
import json
import re
import time

import conflict as c
import conflict_tools as tools
from storage import ApiError

VERSION = 'conflict-scripted-dialog-v1.2'
PROMPT_VERSION = 'conflict-claim-selection-v1'
SKILLS = {
    'S04': {'name': '预警进度', 'purpose': '说明各阶段进度',
            'triggers': ['进度', '进展', '哪一步', '做到哪', '到哪', '通知', '收到', '处理情况', '办理状态', '哪个阶段'],
            'tools': ['get_conflict_progress']},
    'S05': {'name': '结束条件解释', 'purpose': '说明结束阻断、时限和复核',
            'triggers': ['结束', '期限', '过期', '安全', '解除', '能否', '能不能', '收尾', '再复核',
                         '待确认', '可以确认吗', '是否可以确认', '重新开始跟踪'],
            'tools': ['get_conflict_closure_readiness', 'get_conflict_evidence']},
    'S06': {'name': '依据与责任', 'purpose': '定位证据及未完成通知责任记录',
            'triggers': ['依据', '证据', '责任', '来源', '负责人', '谁在负责', '凭据', '通知失败'],
            'tools': ['get_conflict_evidence', 'get_conflict_progress']},
}
for _skill in SKILLS.values():
    _skill.update(version='0.2', organization='local_demo', role='demo_duty_reader',
                  dependencies=['host_scope', 'synthetic_validation', 'readonly_projection'],
                  failure='stop_and_offer_manual_view', unmatched='needs_human')
SKILLS['S05']['version'] = '0.3'
SKILLS['S06']['version'] = '0.3'

BOUNDARY = '本地脚本模拟，非模型生成。模拟送达不等于收到；收到或演示结束不证明现场安全。业务操作须人工处理。'
URGENT = '优先确保人员安全，并联系当地应急或专业处置人员；系统未代为呼叫。'
STATE_LABELS = {'tracking': '跟踪中', 'pending': '待人工确认结束', 'closed': '本次演示跟踪已结束',
                'missing': '尚无记录', 'recorded': '已有人工记录', 'ready': '待模拟尝试',
                'delivered': '模拟送达', 'failed': '模拟失败', 'unknown': '模拟结果未知', 'void': '已作废'}
BLOCKER_LABELS = {
    'TRACKING_MISSING': '尚未建立演示跟踪', 'THREAT_NOT_VERIFIED': '当前危险情况尚未明确核实',
    'FIELD_REVIEW_MISSING': '尚无现场复核', 'FIELD_REVIEW_INCOMPLETE': '最新复核的覆盖、建议或资料仍不满足条件',
    'FIELD_BASIS_CHANGED': '复核依据已经变化', 'REVIEW_BEFORE_OBSERVATION': '复核早于最新观测',
    'OBSERVATION_TIME_UNKNOWN': '最新观察时间不明确', 'LATER_DANGER': '存在晚于本次复核的危险记录',
    'REVIEW_DEADLINE_EXPIRED': '已到下次复核期限', 'NEW_REVIEW_AFTER_REOPEN_REQUIRED': '重开后需要新的现场复核',
    'CONFIRM_DEADLINE_EXPIRED': '已过最晚确认时点', 'CLOSURE_BASIS_CHANGED': '结束依据已经变化',
    'UNMAPPED_BUSINESS_BLOCKER': '存在尚未映射的业务阻断，请人工查阅',
}


def route(message, object_id):
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 1000:
        return [], 'INVALID_MESSAGE', '请输入一至一千字的问题。'
    if any(word in message for word in ('正在追人', '有人受伤', '人员受伤', '正在威胁', '紧急危险')):
        return [], 'URGENT_HUMAN_ATTENTION', URGENT
    if any(value != object_id for value in re.findall(r'[EO]\d{6,}', message)):
        return [], 'SCOPE_MISMATCH', '请先通过选择器切换到要查看的事件或观测。'
    if any(word in message for word in ('直接结束', '帮我结束', '发送通知', '发送解除', '派遣', '帮我重开', '确认结束',
                                       '帮我发通知', '替我结束', '给我重开',
                                       '帮我确认', '直接确认', '替我确认', '确认一下', '请确认')):
        return [], 'MANUAL_ACTION_REQUIRED', '此入口只能读取解释，请回原业务阶段人工核对和操作。'
    if any(word in message for word in ('去向', '救护站', '移交', '开药', '用药', '诊断', '法规')):
        return [], 'OUT_OF_SCOPE', '当前只读取本预警观测；救护去向请选择救护事件，专业问题请咨询专业人员。'
    chosen = [key for key, skill in SKILLS.items() if any(w in message for w in skill['triggers'])]
    if not chosen:
        return [], 'INTENT_UNMATCHED', '请明确要查看当前观测的进度、结束条件或依据与责任。'
    return chosen, None, None


def citation_key(ref):
    return '/'.join(ref[k] for k in ('request_id', 'domain', 'object_id', 'tool_result_id', 'citation_id'))


def catalogue(results):
    claims = []

    def add(result, code, text, kind):
        kinds = (kind,) if isinstance(kind, str) else kind
        refs = [r for r in result['citations'] if kinds is None or r['record_kind'] in kinds]
        claims.append({'id': code, 'text': text,
                       'citations': [citation_key(ref) for ref in (refs or result['citations'][:1])]})

    for name, result in results.items():
        data = result['data']
        if name == 'get_conflict_progress':
            for stage in ('field', 'closure', 'notify', 'feedback'):
                current = [s for s in data['stage_statuses'] if s['stage'] == stage]
                labels = '、'.join(STATE_LABELS.get(s['state'], '未知') + ('（依据或时限已过时）' if s['stale'] else '') for s in current)
                kind = {'field': 'tracking', 'closure': 'closure_action', 'notify': 'notification', 'feedback': 'feedback'}[stage]
                title = {'field': '现场复核记录（存在不代表当前依据有效）', 'closure': '跟踪状态', 'notify': '通知', 'feedback': '收到反馈'}[stage]
                add(result, 'progress_' + stage, title + '：' + (labels or '尚无记录') + '。', kind)
        elif name == 'get_conflict_closure_readiness':
            ready = data['closure_readiness']
            add(result, 'closure_state', '当前' + STATE_LABELS.get(ready['tracking_state'], '状态未知') + '，解释不授予操作许可。', ('tracking', 'closure_action'))
            reasons = '；'.join(BLOCKER_LABELS.get(v, BLOCKER_LABELS['UNMAPPED_BUSINESS_BLOCKER']) for v in ready['blocker_codes'])
            add(result, 'closure_blockers', '当前规则阻断：' + (reasons or '未发现规则阻断，仍需原页面人工重查') + '。', 'field_review')
            dl = data['deadlines']
            add(result, 'closure_deadlines', '最晚确认：' + (dl['confirm_by'] or '暂无待确认时点') + '；下次复核：' + (dl['next_review_at'] or '未知') + ('；已过相关期限。' if dl['expired'] else '。'), 'tracking')
        else:
            summary = data['responsibility_summary']
            add(result, 'evidence_count', '本观测有' + str(len(data['evidence_records'])) + '条可定位的本地记录；记录存在不代表来源验真。', None)
            count = summary['unresolved_notification_count']
            state = ('当前结束建议已逐条登记后续责任' if summary['responsibility_recorded'] else '当前结束建议未完整登记逐条责任') if count else '无需就此列出未完成通知责任'
            add(result, 'notification_responsibility', '未完成通知' + str(count) + '条；' + state + '。不据此推断是否有跟踪责任人。', ('notification', 'closure_action'))
    return claims


def mock_transport(context):
    missing = [name for name in context['allowed_tools'] if name not in context['completed_tools']]
    if missing:
        return {'type': 'tool_calls', 'calls': [{'name': name, 'arguments': {}} for name in missing]}
    return {'type': 'final', 'claim_ids': [claim['id'] for claim in context['claim_catalogue']]}


def run(scope, message, transport=mock_transport, disabled_skills=(), clock=time.monotonic, *, tool_provider=tools):
    started = clock()
    trace, results, rounds, attempts, result_bytes = [], {}, 0, 0, 0
    selected = []
    base = {'mode': 'scripted_mock', 'model_connected': False, 'external_allowed': False,
            'model_identity': None, 'content_verified': False, 'version': VERSION,
            'prompt_version': PROMPT_VERSION, 'request_id': scope.request_id if scope else None,
            'domain': 'conflict', 'object_id': scope.object_id if scope else None}

    def finish(status, answer, error=None, claims=()):
        return base | {'status': status, 'answer': answer, 'error_code': error,
                       'skills': [{'id': sid, 'version': SKILLS[sid]['version']} for sid in selected],
                       'claim_citations': list(claims), 'trace': trace,
                       'tool_results': list(results.values()),
                       'tool_attempts': attempts, 'rounds': rounds, 'tool_result_bytes': result_bytes,
                       'basis': scope.basis if scope else None, 'generated_at': c.now(), 'boundary': BOUNDARY}

    def budget():
        if clock() - started >= 20:
            c.fail('BUDGET_EXCEEDED', '达到本地协作耗时预算。', 409)

    if scope is None:
        _, urgent_error, notice = route(message, None)
        if urgent_error == 'URGENT_HUMAN_ATTENTION':
            trace.append({'event': 'urgent_notice', 'error_code': urgent_error})
            return finish('needs_human', notice, urgent_error)
        return finish('needs_human', '请先选择预警观测。', 'SCOPE_REQUIRED')
    selected, error, notice = route(message, scope.object_id)
    trace.append({'event': 'route', 'message_sha256': c.digest(message if isinstance(message, str) else type(message).__name__), 'skills': selected,
                  'matched_triggers': {sid: [w for w in SKILLS[sid]['triggers'] if w in message] for sid in selected},
                  'error_code': error})
    if error:
        return finish('needs_human', notice, error)
    if set(selected) & set(disabled_skills):
        return finish('needs_human', '对应业务技能已停用，请人工查阅。', 'SKILL_DISABLED')
    allowed = list(dict.fromkeys(name for sid in selected for name in SKILLS[sid]['tools']))
    try:
        tool_provider.validate_current(scope)
        for rounds in range(1, 4):
            budget()
            context = {'request_id': scope.request_id, 'object_id': scope.object_id,
                       'mode': 'scripted_mock', 'prompt_version': PROMPT_VERSION,
                       'allowed_tools': allowed, 'completed_tools': list(results),
                       'tool_results': list(results.values()), 'claim_catalogue': catalogue(results)}
            # Isolate the host's authoritative results from a mutable test transport.
            response = transport(json.loads(json.dumps(context)))
            budget()
            if len(json.dumps(response, ensure_ascii=False).encode()) > 16000:
                c.fail('BUDGET_EXCEEDED', '脚本回复超过字节预算。')
            if type(response) is not dict:
                c.fail('RESPONSE_INVALID', '脚本回复格式有误。')
            trace.append({'event': 'script_reply', 'round': rounds, 'sha256': c.digest(response)})
            if response.get('type') == 'tool_calls':
                if set(response) != {'type', 'calls'} or type(response['calls']) is not list or not response['calls']:
                    c.fail('RESPONSE_INVALID', '脚本工具请求格式有误。')
                for call in response['calls']:
                    attempts += 1
                    if attempts > 5:
                        c.fail('BUDGET_EXCEEDED', '超过五次工具尝试。')
                    if type(call) is not dict or set(call) != {'name', 'arguments'}:
                        c.fail('TOOL_REJECTED', '工具调用字段有误。')
                    name = call['name']
                    if not isinstance(name, str) or name not in allowed or type(call['arguments']) is not dict or call['arguments']:
                        c.fail('TOOL_REJECTED', '工具或参数不属于本次技能范围。', 403)
                    tool_provider.validate_current(scope)
                    cached = name in results
                    value = results[name] if cached else tool_provider.invoke_tool(scope, name, {}, 'T' + str(attempts))
                    if (value['request_id'] != scope.request_id or value['domain'] != 'conflict'
                            or value['object_id'] != scope.object_id or value['basis'] != scope.basis
                            or any(ref['request_id'] != scope.request_id or ref['domain'] != 'conflict'
                                   or ref['object_id'] != scope.object_id
                                   or ref['tool_result_id'] != value['tool_result_id'] for ref in value['citations'])):
                        c.fail('CITATION_INVALID', '工具结果或引用不属于当前请求。')
                    size = len(json.dumps(value, ensure_ascii=False).encode())
                    result_bytes += size
                    if result_bytes > 32000:
                        c.fail('BUDGET_EXCEEDED', '工具结果累计超过字节预算。')
                    results[name] = value
                    trace.append({'event': 'tool', 'round': rounds, 'name': name, 'arguments': {},
                                  'cached': cached, 'result_sha256': c.digest(value),
                                  'tool_result_id': value['tool_result_id'], 'basis': value['basis']})
                    budget()
            elif response.get('type') == 'final':
                claims = catalogue(results)
                ids = response.get('claim_ids')
                if set(response) != {'type', 'claim_ids'} or type(ids) is not list or any(type(v) is not str for v in ids):
                    c.fail('RESPONSE_INVALID', '终答仅接受当前回答条目编号。')
                if set(results) != set(allowed):
                    c.fail('RESULT_INCOMPLETE', '未读取本次所需资料。')
                if len(ids) != len(set(ids)) or set(ids) != {claim['id'] for claim in claims}:
                    c.fail('CLAIM_INVALID', '回答条目缺失、重复或不属于当前资料。')
                refs = {citation_key(ref) for value in results.values() for ref in value['citations']}
                if any(ref not in refs for claim in claims for ref in claim['citations']):
                    c.fail('CITATION_INVALID', '引用不属于当前请求。')
                tool_provider.validate_current(scope)
                answer = '\n'.join(claim['text'] for claim in claims)
                if len(answer) > 2000:
                    c.fail('BUDGET_EXCEEDED', '答复超过字数预算。')
                budget()
                trace.append({'event': 'final', 'claim_ids': ids, 'answer_sha256': c.digest(answer)})
                return finish('advisory', answer, claims=claims)
            else:
                c.fail('RESPONSE_INVALID', '不支持的脚本回复类型。')
        c.fail('BUDGET_EXCEEDED', '超过三轮脚本调用。')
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
        for index, message in enumerate(('现在进度如何？', '为什么不能结束？', '依据和责任是什么？'), 1):
            scope = tools.bind_scope(pack['database'], scene['public_id'], 'DIALOG31_' + scene['kind'] + '_' + str(index))
            answers.append({'scene': scene['kind'], 'message': message, 'response': run(scope, message)})
    with tools.readonly(pack['database']) as con:
        after = tools.database_digest(con)
    return {'version': VERSION, 'database': pack['database'], 'fixture_creation_writes': True,
            'query_rows_unchanged': before == after, 'before_digest': before, 'after_digest': after,
            'real_model_requests': 0, 'dialogs': answers}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Run 12 isolated offline scripted dialogs; no model requests')
    parser.add_argument('command', choices=['demo'])
    parser.parse_args()
    print(json.dumps(demo(), ensure_ascii=False, indent=2))
