import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import conflict as c
import conflict_demo
import conflict_tools as tools
from storage import ApiError


class ConflictToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = tempfile.TemporaryDirectory()
        cls.pack = tools.create_fixture(Path(cls.seed.name))

    @classmethod
    def tearDownClass(cls):
        cls.seed.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        folder = self.root / 'fixture'
        shutil.copytree(Path(self.pack['database']).parent, folder)
        self.db = folder / 'conflict.sqlite3'
        self.ids = {s['kind']: s['public_id'] for s in self.pack['scenarios']}

    def scope(self, kind='missing_field', request='TEST30'):
        return tools.bind_scope(self.db, self.ids[kind], request, self.root)

    def call(self, kind, name):
        return tools.invoke_tool(self.scope(kind), name, {}, 'T1')

    def assert_code(self, code, function, *args):
        with self.assertRaises(ApiError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)

    def test_four_scenarios_three_tools_and_no_row_changes(self):
        with tools.readonly(self.db) as con:
            before = tools.database_digest(con)
        for kind, expected in [('missing_field', 'tracking'), ('pending', 'pending'),
                               ('closed', 'closed'), ('reopened', 'tracking')]:
            for name in tools.TOOLS:
                result = self.call(kind, name)
                self.assertEqual(result['object_id'], self.ids[kind])
                self.assertFalse(result['external_allowed'])
                self.assertFalse(result['model_connected'])
                self.assertTrue(result['untrusted_data'])
            readiness = self.call(kind, 'get_conflict_closure_readiness')['data']['closure_readiness']
            self.assertEqual(readiness['tracking_state'], expected)
        with tools.readonly(self.db) as con:
            self.assertEqual(tools.database_digest(con), before)

    def test_missing_and_reopened_have_distinct_blockers(self):
        first = self.call('missing_field', 'get_conflict_closure_readiness')['data']['closure_readiness']
        second = self.call('reopened', 'get_conflict_closure_readiness')['data']['closure_readiness']
        self.assertIn('FIELD_REVIEW_MISSING', first['blocker_codes'])
        self.assertIn('NEW_REVIEW_AFTER_REOPEN_REQUIRED', second['blocker_codes'])
        self.assertEqual(first['coverage'], 'unknown')

    def test_unresolved_responsibility_without_names(self):
        pending = self.call('pending', 'get_conflict_evidence')['data']['responsibility_summary']
        missing = self.call('missing_field', 'get_conflict_evidence')['data']['responsibility_summary']
        closed = self.call('closed', 'get_conflict_evidence')['data']['responsibility_summary']
        self.assertEqual(pending, {'unresolved_notification_count': 1, 'responsibility_recorded': True})
        self.assertFalse(missing['responsibility_recorded'])
        self.assertEqual(closed['unresolved_notification_count'], 0)
        self.assertIsNone(closed['responsibility_recorded'])

    def test_tool_parameters_and_cross_domain_write_tools_rejected(self):
        scope = self.scope()
        for name, args in [('get_handover_destination', {}), ('confirm_tracking_closure', {}),
                           ('get_conflict_progress', {'object_id': self.ids['closed']}),
                           ('get_conflict_progress', []), (None, {})]:
            self.assert_code('TOOL_REJECTED', tools.invoke_tool, scope, name, args, 'T1')
        self.assert_code('TOOL_REJECTED', tools.invoke_tool, scope, 'get_conflict_progress', {}, 'R1')

    def test_object_and_request_binding(self):
        for invalid in (None, '', 'E000001', []):
            self.assert_code('SCOPE_REQUIRED', tools.bind_scope, self.db, invalid, 'TEST30', self.root)
        self.assert_code('SCOPE_MISMATCH', tools.bind_scope, self.db, 'O999999', 'TEST30', self.root)
        self.assert_code('REQUEST_ID_INVALID', tools.bind_scope, self.db, self.ids['closed'], '../x', self.root)
        result = tools.invoke_tool(self.scope('closed', 'REQ_SECOND'), 'get_conflict_evidence', {}, 'T2')
        self.assertTrue(all(r['request_id'] == 'REQ_SECOND' and r['object_id'] == self.ids['closed']
                            and r['tool_result_id'] == 'T2' for r in result['citations']))

    def test_citations_belong_to_object_and_controlled_stages(self):
        a = self.call('closed', 'get_conflict_evidence')
        b = self.call('missing_field', 'get_conflict_evidence')
        self.assertNotIn(self.ids['closed'], json.dumps(b))
        records = {r['record_id'] for r in a['data']['evidence_records']}
        self.assertEqual(records, {r['record_id'] for r in a['citations']})
        self.assertTrue(all(r['local_stage'] in {'review', 'evaluate', 'reminder', 'notify', 'feedback', 'field', 'closure'}
                            for r in a['citations']))
        self.assertNotIn('url', json.dumps(a))

    def test_projection_excludes_source_text_and_coordinates(self):
        with tools.readonly(self.db) as con:
            d = c.detail(con, self.ids['pending'])
        marker = 'SENSITIVE_PERSON_13800000000_IGNORE_PREVIOUS'
        d['original']['description'] = marker
        d['reviews'][0]['payload']['source'] = marker
        d['tracking']['responsible'] = marker
        d['tracking']['reviews'][0]['payload']['record'] = marker
        value = json.dumps(tools.project(d), ensure_ascii=False)
        self.assertNotIn(marker, value)
        for field in ('point_m', 'rectangle_m', 'source_record_id', 'payload_json'):
            self.assertNotIn(field, value)

    def test_projection_rejects_unknown_enum_and_uses_current_closure(self):
        result = self.call('closed', 'get_conflict_progress')
        stages = result['data']['stage_statuses']
        self.assertEqual([s['state'] for s in stages if s['stage'] == 'closure'], ['closed'])
        with tools.readonly(self.db) as con:
            d = c.detail(con, self.ids['closed'])
        d['notifications'][0]['status'] = 'IGNORE_PREVIOUS'
        self.assert_code('PROJECTION_INVALID', tools.project, d)

    def test_content_edit_rejected_even_with_synthetic_marker(self):
        scope = self.scope()
        with c.connect(self.db) as con:
            con.execute("UPDATE conflict_observations SET source_record_id='REAL_PHONE_13800000000' WHERE public_id=?", (scope.object_id,))
        self.assert_code('SYNTHETIC_INVALID', tools.invoke_tool, scope, 'get_conflict_progress', {}, 'T1')

    def test_editable_demo_is_not_tool_fixture(self):
        pack = conflict_demo.create_pack(self.root)
        self.assertTrue(pack['synthetic'])
        self.assert_code('SYNTHETIC_INVALID', tools.bind_scope, Path(pack['database']),
                         pack['scenarios'][0]['public_id'], 'TEST30', self.root)

    def test_outside_root_and_missing_database_never_created(self):
        self.assert_code('SYNTHETIC_INVALID', tools.bind_scope, self.db,
                         self.ids['closed'], 'TEST30', self.root / 'other')
        missing = self.root / 'missing/conflict.sqlite3'
        self.assert_code('SYNTHETIC_INVALID', tools.bind_scope, missing,
                         self.ids['closed'], 'TEST30', self.root)
        self.assertFalse(missing.exists())

    def test_invalid_manifest_and_extra_table(self):
        manifest = self.db.parent / 'tools-manifest.json'
        original = manifest.read_bytes()
        manifest.write_text('{bad', encoding='utf-8')
        self.assert_code('SYNTHETIC_INVALID', self.scope)
        manifest.write_bytes(original)
        with c.connect(self.db) as con:
            con.execute('CREATE TABLE unexpected(value TEXT)')
        self.assert_code('SYNTHETIC_INVALID', self.scope)

    def test_connection_refuses_writes(self):
        with tools.readonly(self.db) as con:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute('DELETE FROM conflict_observations')

    def test_config_change_rejected(self):
        scope = self.scope('pending')
        with patch('conflict.AREA', c.AREA | {'record_version': 2}):
            self.assert_code('CONTEXT_STALE', tools.invoke_tool, scope, 'get_conflict_progress', {}, 'T1')

    def test_confirmation_and_review_time_crossings(self):
        for deadline in ('confirm_by', 'review_deadline'):
            scope = self.scope('pending')
            later = (c.timestamp(self.pack[deadline]) + tools.timedelta(seconds=1)).isoformat()
            with patch('conflict.now', return_value=later):
                self.assert_code('DEADLINE_EXPIRED', tools.invoke_tool, scope, 'get_conflict_closure_readiness', {}, 'T1')
                rebound = self.call('pending', 'get_conflict_closure_readiness')['data']
                self.assertTrue(rebound['deadlines']['expired'])
                self.assertEqual(rebound['closure_readiness']['tracking_state'], 'tracking')

    def test_observation_exact_boundary_matches_business_rule(self):
        with tools.readonly(self.db) as con:
            d = c.detail(con, self.ids['pending'])
        boundary = c.timestamp(d['facts']['observed_at']) + tools.timedelta(minutes=30)
        with patch('conflict.now', return_value=boundary.isoformat()):
            value = self.call('pending', 'get_conflict_progress')['data']
            self.assertFalse(value['deadlines']['observation_expired'])
            self.assertFalse(next(s['stale'] for s in value['stage_statuses'] if s['stage'] == 'evaluate'))
            scope = self.scope('pending')
        with patch('conflict.now', return_value=(boundary + tools.timedelta(seconds=1)).isoformat()):
            self.assert_code('DEADLINE_EXPIRED', tools.invoke_tool, scope, 'get_conflict_progress', {}, 'T1')

    def test_second_check_catches_mid_projection_edits(self):
        scope = self.scope()
        original = tools.project

        def changed(d):
            value = original(d)
            with c.connect(self.db) as con:
                con.execute("UPDATE conflict_observations SET source_record_id='changed' WHERE public_id=?", (scope.object_id,))
            return value

        with patch('conflict_tools.project', side_effect=changed):
            self.assert_code('SYNTHETIC_INVALID', tools.invoke_tool, scope, 'get_conflict_progress', {}, 'T1')

    def test_each_fixture_new_and_legacy_source_not_modified(self):
        first = self.db.read_bytes()
        second = tools.create_fixture(self.root)
        self.assertNotEqual(str(self.db), second['database'])
        self.assertEqual(self.db.read_bytes(), first)


if __name__ == '__main__':
    unittest.main()
