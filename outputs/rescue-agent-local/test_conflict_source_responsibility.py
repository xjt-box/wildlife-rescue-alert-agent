"""Closure R sources retain their own responsibility; model inputs remain minimal."""
import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import conflict_model_adapter as adapter
import conflict_model_projection as projection
import conflict_tools as tools
from conflict_dialog_server import source_record
from conflict_model_references import ReferenceStore
from conflict_model_server import mock_send
from test_source_responsibility_fixtures import (
    FIRST_OWNER, FIRST_REASON, LOCAL_MARKER, NEW_OWNER, ORIGINAL_OWNER,
    SECOND_OWNER, SECOND_REASON, create_responsibility_pack,
)


class SourceResponsibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = tempfile.TemporaryDirectory()
        cls.pack = create_responsibility_pack(Path(cls.seed.name))

    @classmethod
    def tearDownClass(cls):
        cls.seed.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(Path(self.pack['database']).parent, self.root / 'fixture')
        self.db = self.root / 'fixture' / 'conflict.sqlite3'
        self.meta = self.pack['responsibility']
        self.ids = {s['kind']: s['public_id'] for s in self.pack['scenarios']}
        self.scope = tools.bind_scope(self.db, self.meta['object_id'], 'SOURCE145D14', self.root)

    def source(self, key, **kwargs):
        return source_record(self.scope, 'closure_action:' + str(self.meta[key]), **kwargs)

    def values(self, value):
        rows = value['rows']
        self.assertEqual(len(rows), len({row['label'] for row in rows}), 'Each row needs an unambiguous label')
        return {row['label']: row['value'] for row in rows}

    def assert_original_plans(self, rows):
        first, second = self.meta['notification_ids']
        self.assertEqual(rows.get('原建议后续责任'), ORIGINAL_OWNER)
        self.assertEqual(rows.get('原建议最晚确认时点'), self.pack['confirm_by'])
        self.assertEqual(rows.get(f'通知 {first} 后续说明'), FIRST_REASON)
        self.assertEqual(rows.get(f'通知 {first} 后续责任'), FIRST_OWNER)
        self.assertEqual(rows.get(f'通知 {second} 后续说明'), SECOND_REASON)
        self.assertEqual(rows.get(f'通知 {second} 后续责任'), SECOND_OWNER)

    def test_single_submission_reads_its_own_responsibility_and_deadline(self):
        rows = self.values(self.source('single_submit_id'))
        notice = self.meta['notification_ids'][0]
        self.assertEqual(rows.get('原建议后续责任'), '合成后续观察岗')
        self.assertEqual(rows.get('原建议最晚确认时点'), self.pack['confirm_by'])
        self.assertEqual(rows.get(f'通知 {notice} 后续说明'), '继续核对模拟通知')
        self.assertEqual(rows.get(f'通知 {notice} 后续责任'), '合成联络岗')

    def test_two_notifications_keep_distinct_reasons_and_owners(self):
        rows = self.values(self.source('two_submit_id'))
        self.assert_original_plans(rows)
        plan_labels = [label for label in rows if label.startswith('通知 ')]
        self.assertEqual(len(plan_labels), 4)

    def test_confirmation_uses_frozen_proposal_but_outer_actor_and_reason(self):
        rows = self.values(self.source('confirm_id'))
        self.assertEqual(rows['操作'], '确认结束')
        self.assertEqual(rows['操作人'], '独立确认人')
        self.assertEqual(rows['理由'], '确认动作自身理由')
        self.assert_original_plans(rows)
        self.assertNotIn('原建议提交人', json.dumps(rows, ensure_ascii=False))

    def test_later_submission_does_not_replace_historical_responsibility(self):
        before = self.db.read_bytes()
        latest = self.values(self.source('latest_submit_id'))
        old = self.values(self.source('two_submit_id'))
        self.assertEqual(latest.get('原建议后续责任'), NEW_OWNER)
        self.assert_original_plans(old)
        self.assertNotIn(NEW_OWNER, json.dumps(old, ensure_ascii=False))
        self.assertNotIn(ORIGINAL_OWNER, json.dumps(latest, ensure_ascii=False))
        self.assertEqual(before, self.db.read_bytes())

    def test_withdraw_and_reopen_do_not_inherit_any_proposal_plans(self):
        for key, actor, reason in [
            ('withdraw_id', '撤回操作人', '撤回旧建议后补充第二条通知'),
            ('reopen_id', '重新打开操作人', '出现新的合成线索'),
        ]:
            with self.subTest(action=key):
                rows = self.values(self.source(key))
                self.assertEqual(rows['操作人'], actor)
                self.assertEqual(rows['理由'], reason)
                self.assertFalse(any(label.startswith('原建议') or label.startswith('通知 ')
                                     or label == '未完成通知后续计划' for label in rows))
                self.assertNotIn(LOCAL_MARKER, json.dumps(rows, ensure_ascii=False))

    def test_explicit_empty_plan_is_distinct_from_missing_historical_plan(self):
        closed = tools.bind_scope(self.db, self.ids['closed'], 'EMPTY145D14', self.root)
        detail = tools.validate_current(closed)
        submit = next(h for h in detail['tracking']['closure']['history'] if h['action'] == 'submit')
        self.assertEqual(submit['payload']['unresolved'], [])
        rows = self.values(source_record(closed, 'closure_action:' + str(submit['id'])))
        self.assertIn('无未完成通知', rows.get('未完成通知后续计划', ''))
        for missing in (None, {}, 'not-a-list'):
            altered = copy.deepcopy(tools.validate_current(self.scope))
            historical = next(h for h in altered['tracking']['closure']['history']
                              if h['id'] == self.meta['two_submit_id'])
            if missing is None:
                historical['payload'].pop('unresolved')
            else:
                historical['payload']['unresolved'] = missing
            # A malformed *historical* payload leaves the latest business projection valid.
            provider = SimpleNamespace(validate_current=lambda scope: copy.deepcopy(altered))
            with self.subTest(missing=missing):
                rows = self.values(self.source('two_submit_id', tool_provider=provider))
                label = rows.get('未完成通知后续计划', '')
                self.assertTrue('未记录' in label or '未保存' in label, label)
                self.assertNotIn('无未完成通知', label)
                self.assertFalse(any(name.startswith('通知 ') for name in rows))

    def test_missing_confirmation_proposal_never_borrows_current_or_previous_submit(self):
        altered = copy.deepcopy(tools.validate_current(self.scope))
        historical = next(h for h in altered['tracking']['closure']['history']
                          if h['id'] == self.meta['confirm_id'])
        historical['payload'].pop('proposal')
        provider = SimpleNamespace(validate_current=lambda scope: copy.deepcopy(altered))
        rows = self.values(self.source('confirm_id', tool_provider=provider))
        self.assertEqual(rows['操作人'], '独立确认人')
        self.assertEqual(rows['理由'], '确认动作自身理由')
        self.assertEqual(rows.get('原建议后续责任'), '未记录')
        self.assertEqual(rows.get('原建议最晚确认时点'), '未记录')
        self.assertFalse(any(label.startswith('通知 ') for label in rows))
        self.assertNotIn(LOCAL_MARKER, json.dumps(rows, ensure_ascii=False))

    def test_incomplete_historical_item_does_not_hide_other_saved_plans(self):
        for incomplete in ({'reason': 'unbound explanation', 'responsible': 'unbound owner'}, None):
            altered = copy.deepcopy(tools.validate_current(self.scope))
            historical = next(h for h in altered['tracking']['closure']['history']
                              if h['id'] == self.meta['two_submit_id'])
            historical['payload']['unresolved'][0] = incomplete
            provider = SimpleNamespace(validate_current=lambda scope: copy.deepcopy(altered))
            with self.subTest(item=incomplete):
                rows = self.values(self.source('two_submit_id', tool_provider=provider))
                self.assertEqual(rows['操作'], '提交建议')
                self.assertIn('通知编号', rows.get('第 1 条通知计划', ''))
                self.assertIn('人工核对', rows.get('第 1 条通知计划', ''))
                first, second = self.meta['notification_ids']
                self.assertNotIn(f'通知 {first} 后续责任', rows)
                self.assertEqual(rows.get(f'通知 {second} 后续说明'), SECOND_REASON)
                self.assertEqual(rows.get(f'通知 {second} 后续责任'), SECOND_OWNER)

    def test_raw_html_marker_is_local_to_r_source_not_projections_t_or_adapter_payloads(self):
        before = self.db.read_bytes()
        bindings = [{'id': 'T' + str(index), 'name': name}
                    for index, name in enumerate(tools.TOOLS, 1)]
        store = ReferenceStore()
        references = store.create(self.scope, bindings)
        source_records = tools.project(tools.validate_current(self.scope))['evidence_records']
        target = 'closure_action:' + str(self.meta['two_submit_id'])
        alias = 'R' + str(next(index for index, row in enumerate(source_records, 1)
                             if row['record_id'] == target))
        r_view = store.read(self.scope.object_id, references['token'], alias)
        rows = self.values(r_view['data'])
        self.assertEqual(rows.get('原建议后续责任'), ORIGINAL_OWNER)
        self.assertIn(LOCAL_MARKER, json.dumps(r_view, ensure_ascii=False))
        self.assertTrue(r_view['local_only'])
        outward = []
        for question in sorted(projection.QUESTIONS):
            outward.append(projection.build(self.scope, question))
        for binding in bindings:
            outward.append(store.read(self.scope.object_id, references['token'], binding['id']))
        sent = []

        def capture_send(payload, timeout):
            sent.append(copy.deepcopy(payload))
            return mock_send(payload, timeout)

        result = adapter.run(self.scope, 'evidence', capture_send)
        self.assertEqual(result['status'], 'advisory')
        self.assertEqual(len(sent), 2)
        self.assertTrue(any(m['role'] == 'tool' for m in sent[-1]['messages']))
        outward.extend(sent)
        encoded = json.dumps(outward, ensure_ascii=False)
        for secret in (LOCAL_MARKER, ORIGINAL_OWNER, FIRST_REASON, FIRST_OWNER,
                       SECOND_REASON, SECOND_OWNER, NEW_OWNER, 'notification_id', 'closure_action:'):
            self.assertNotIn(secret, encoded)
        self.assertEqual(before, self.db.read_bytes())


if __name__ == '__main__':
    unittest.main()
