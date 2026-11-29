"""Test-only, newly generated business-action fixtures for local source drilldown."""
import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import conflict as c
import conflict_demo
import conflict_tools as tools


LOCAL_MARKER = 'D145D14_LOCAL_ONLY <img src=x onerror=alert(14514)>'
ORIGINAL_OWNER = '原建议总责任岗 ' + LOCAL_MARKER
FIRST_REASON = '第一条通知继续核对收到记录 ' + LOCAL_MARKER
FIRST_OWNER = '第一条通知联络甲岗'
SECOND_REASON = '第二条通知另行核对模拟结果'
SECOND_OWNER = '第二条通知联络乙岗'
NEW_OWNER = '后续新建议总责任岗'


def create_responsibility_pack(root):
    """Return a tools-compatible pack with legal submit/withdraw/confirm/reopen history.

    Only a new conflict_demo database is written. The four ordinary scenarios stay
    available. ``responsibility`` identifies historical rows and two distinct plans
    in the pending scenario; sealing happens after all legal business operations.
    """
    pack = conflict_demo.create_pack(root)
    db = Path(pack['database'])
    object_id = next(s['public_id'] for s in pack['scenarios'] if s['kind'] == 'pending')
    instant = (c.timestamp(pack['created_at']) - timedelta(minutes=4)).isoformat(timespec='seconds')
    traces = json.loads((db.parent / 'trace.json').read_text(encoding='utf-8'))

    def detail():
        with c.connect(db) as con:
            return c.detail(con, object_id)

    def run(action, payload):
        key = 'source-responsibility-' + str(len(traces) + 1)
        value, replayed = c.perform(db, action, object_id, payload, key, 'REQ_' + key)
        traces.append({'action': action, 'public_id': object_id, 'payload': payload,
                       'response': value, 'replayed': replayed})
        return value

    def closure_payload(actor, reason, basis=False):
        d = detail()
        t, cl = d['tracking'], d['tracking']['closure']
        p = {'expected_version': d['record_version'], 'expected_tracking_version': t['version'],
             'expected_closure_version': cl['version'], 'actor': actor, 'reason': reason}
        if basis:
            p['expected_basis'] = cl['basis_digest']
        return p

    def newest_id():
        return detail()['tracking']['closure']['history'][0]['id']

    def field_review():
        d = detail()
        p = dict(d['tracking']['reviews'][0]['payload'])
        p.update(expected_version=d['record_version'], expected_tracking_version=d['tracking']['version'],
                 started_at=instant, ended_at=instant, next_review_at=pack['review_deadline'])
        run('record_field_review', p)

    with patch('conflict.now', return_value=instant):
        metadata = {'object_id': object_id, 'single_submit_id': newest_id()}
        run('withdraw_tracking_closure', closure_payload('撤回操作人', '撤回旧建议后补充第二条通知'))
        metadata['withdraw_id'] = newest_id()
        d = detail()
        run('revise_draft', {'expected_version': d['record_version'],
                            'expected_draft_version': d['reminders'][0]['version'],
                            'content': '合成第二条通知，单独留待核对', 'editor': '合成编辑人', 'reason': '建立第二条通知'})
        d = detail()
        run('review_draft', {'expected_version': d['record_version'],
                            'expected_draft_version': d['reminders'][0]['version'],
                            'reviewer': '合成审阅人', 'note': '合成核对',
                            'checked_facts': True, 'checked_content': True})
        d = detail()
        run('confirm_notification', {'expected_version': d['record_version'],
                                     'expected_draft_version': d['reminders'][0]['version'],
                                     'actor': '合成确认人', 'note': '只建立本机模拟通知', 'checked': True})
        field_review()
        notice_ids = sorted(n['id'] for n in detail()['tracking']['closure']['unresolved_notifications'])
        if len(notice_ids) != 2:
            raise AssertionError('Two legal unresolved notifications required')
        original_plans = [
            {'notification_id': notice_ids[0], 'reason': FIRST_REASON, 'responsible': FIRST_OWNER},
            {'notification_id': notice_ids[1], 'reason': SECOND_REASON, 'responsible': SECOND_OWNER},
        ]
        run('submit_tracking_closure', closure_payload('原建议提交人', '原建议提交理由', True) | {
            'checked_signals': True, 'responsible': ORIGINAL_OWNER,
            'confirm_by': pack['confirm_by'], 'unresolved': original_plans})
        metadata['two_submit_id'] = newest_id()
        run('confirm_tracking_closure', closure_payload('独立确认人', '确认动作自身理由', True) | {
            'checked_evidence': True, 'checked_unresolved': True})
        metadata['confirm_id'] = newest_id()
        run('reopen_tracking', closure_payload('重新打开操作人', '出现新的合成线索') | {
            'source': 'D145D14-新线索引用', 'responsible': '重新打开后的巡护岗',
            'next_review_at': pack['review_deadline']})
        metadata['reopen_id'] = newest_id()
        field_review()
        newer_plans = [
            {'notification_id': notice_ids[0], 'reason': '新建议的第一条说明', 'responsible': '新建议甲岗'},
            {'notification_id': notice_ids[1], 'reason': '新建议的第二条说明', 'responsible': '新建议乙岗'},
        ]
        run('submit_tracking_closure', closure_payload('新建议提交人', '新建议自身理由', True) | {
            'checked_signals': True, 'responsible': NEW_OWNER,
            'confirm_by': pack['confirm_by'], 'unresolved': newer_plans})
        metadata.update(latest_submit_id=newest_id(), notification_ids=notice_ids,
                        original_plans=original_plans, newer_plans=newer_plans, local_marker=LOCAL_MARKER)
    pack['responsibility'] = metadata
    for scene in pack['scenarios']:
        if scene['kind'] == 'pending':
            scene['label'] = '逐通知责任：两条通知及确认、撤回、重开历史'
            scene['state_at_creation'] = 'pending'
    with tools.readonly(db) as con:
        marker = {'version': tools.VERSION, 'database_digest': tools.database_digest(con),
                  'object_ids': [s['public_id'] for s in pack['scenarios']]}
    (db.parent / 'tools-manifest.json').write_text(json.dumps(marker, indent=2), encoding='utf-8')
    (db.parent / 'manifest.json').write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding='utf-8')
    (db.parent / 'trace.json').write_text(json.dumps(traces, ensure_ascii=False, indent=2), encoding='utf-8')
    return pack
