"""Minimal synthetic-only projection. No transport, model or business writes."""
import conflict_tools as tools

VERSION = 'conflict-synthetic-model-projection-v2'
QUESTIONS = {'progress', 'closure', 'evidence'}
BLOCKERS = set(tools.BLOCKERS.values()) | {
    'TRACKING_MISSING', 'CONFIRM_DEADLINE_EXPIRED', 'CLOSURE_BASIS_CHANGED'}


def build(scope, question):
    if not isinstance(question, str) or question not in QUESTIONS:
        tools.c.fail('QUESTION_NOT_ALLOWED', '请选择固定的预警合成问题。', 422)
    detail = tools.validate_current(scope)
    source = tools.project(detail)
    readiness = source['closure_readiness']
    if any(code not in BLOCKERS for code in readiness['blocker_codes']):
        tools.c.fail('PROJECTION_INVALID', '存在未映射的结束条件，请人工核对。', 422)
    threat = detail['facts'].get('personnel_threat', 'unknown')
    if threat not in {'unknown', 'reported_ongoing_danger', 'no_current_threat_reported'}:
        tools.c.fail('PROJECTION_INVALID', '人员危险状态无效，请人工核对。', 422)
    # Record aliases are request-local; callers keep actual source identities locally.
    records = source['evidence_records']
    aliases = {row['record_id']: 'R' + str(i + 1) for i, row in enumerate(records)}
    stages = [{'stage': row['stage'], 'state': row['state'], 'stale': row['stale'],
               'citations': [aliases[rid] for rid in row['record_ids']]}
              for row in source['stage_statuses']]
    data = {
        'personnel_threat': threat,
        'closure_readiness': {key: readiness[key] for key in (
            'tracking_state', 'blocker_codes', 'coverage', 'review_conclusion', 'basis_stale')},
        'deadline_status': {key: source['deadlines'][key] for key in (
            'confirm_expired', 'review_expired', 'observation_expired')},
    }
    state = readiness['tracking_state']
    data['closure_readiness']['current_interpretation'] = (
        'already_closed' if state == 'closed' else
        'requires_fresh_review' if 'NEW_REVIEW_AFTER_REOPEN_REQUIRED' in readiness['blocker_codes'] else
        'blocked' if readiness['blocker_codes'] else
        'awaiting_human_confirmation' if state == 'pending' else 'human_review_required')
    if question == 'progress':
        data['stages'] = stages
    if question in {'closure', 'evidence'}:
        responsibility = source['responsibility_summary']
        data['responsibility'] = {
            'unresolved_notification_count': responsibility['unresolved_notification_count'],
            'status': ('not_applicable' if responsibility['unresolved_notification_count'] == 0 else
                       'recorded' if responsibility['responsibility_recorded'] else 'missing')}
        data['notifications'] = [{'citation': aliases['notification:' + str(n['id'])],
                                  'status': n['status'],
                                  'received_confirmed': bool(n['received_confirmed']),
                                  'receipt_status': ('confirmed_received' if n['received_confirmed'] else 'not_confirmed'),
                                  'simulated': True} for n in detail['notifications']]
    if question == 'evidence':
        data['records'] = [{'citation': aliases[r['record_id']],
                            'kind': r['record_kind'], 'version': r['version'],
                            'stage': r['local_stage']} for r in records]
    result = {'version': VERSION, 'question': question,
              'object_alias': 'synthetic-observation',
              'synthetic_external_projection': True, 'untrusted_data': True,
              'data': data, 'citations': list(aliases.values())}
    tools.validate_current(scope)
    return result
