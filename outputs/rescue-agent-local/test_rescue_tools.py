import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rescue_tools as tools
import sandbox
from storage import ApiError, connect


class RescueToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.pack = tools.create_fixture(cls.root)
        cls.db = Path(cls.pack['database'])
        cls.ids = {s['id']: s['event_id'] for s in cls.pack['scenarios']}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def scope(self, scene='S01', request='TEST35', db=None):
        return tools.bind_scope(db or self.db, self.ids[scene], request, self.root)

    def value(self, scene, name):
        return tools.invoke_tool(self.scope(scene), name, {}, 'T1')

    def assertCode(self, code, action):
        with self.assertRaises(ApiError) as caught:
            action()
        self.assertEqual(caught.exception.code, code)

    def fresh(self):
        return Path(tools.create_fixture(self.root)['database'])

    def reseal_fault(self, db):
        # A trusted-host fault fixture, not a supported business write or authentication test.
        with connect(db) as con:
            con.row_factory = sqlite3.Row
            manifest = json.loads(con.execute('SELECT payload_json FROM synthetic_manifest').fetchone()[0])
            manifest['database_sha256'] = tools.database_digest(con)
            con.execute('UPDATE synthetic_manifest SET payload_json=?', (json.dumps(manifest),))
            marker = json.loads((db.parent / 'tools-manifest.json').read_text(encoding='utf-8'))
            marker.update(database_digest=manifest['database_sha256'], manifest_digest=tools.fingerprint(manifest),
                          schema_digest=tools.schema_digest(con))
        (db.parent / 'tools-manifest.json').write_text(json.dumps(marker, ensure_ascii=False), encoding='utf-8')

    def test_all_eight_scenes_and_24_reads_preserve_every_row(self):
        with tools.readonly(self.db) as con:
            before = tools.database_digest(con)
        for scene in self.ids:
            for name in tools.TOOLS:
                result = self.value(scene, name)
                self.assertEqual(result['domain'], 'rescue')
                self.assertFalse(result['external_allowed'])
                self.assertFalse(result['model_connected'])
        with tools.readonly(self.db) as con:
            self.assertEqual(before, tools.database_digest(con))

    def test_unverified_facts_and_review_citation_uses_real_column(self):
        first = self.value('S01', 'get_event_facts')
        self.assertFalse(first['data']['fact_summary']['quantity_verified'])
        self.assertEqual(len(first['data']['fact_summary']['missing_fields']), 5)
        second = self.value('S02', 'get_event_facts')
        self.assertTrue(second['data']['fact_summary']['quantity_verified'])
        ref = next(r for r in second['citations'] if r['record_kind'] == 'fact_review')
        self.assertEqual(ref['record_version'], 2)

    def test_task_states_times_and_stale_basis(self):
        for scene, state in [('S02', 'draft'), ('S03', 'accepted'), ('S04', 'completed')]:
            task = self.value(scene, 'get_rescue_progress')['data']['tasks'][0]
            self.assertEqual(task['status'], state)
            self.assertIsNotNone(task['last_action_recorded_at'])
        self.assertTrue(self.value('S08', 'get_rescue_progress')['data']['tasks'][0]['facts_stale'])

    def test_handover_states_aliases_and_empty_snapshots(self):
        for scene, state in [('S05', 'pending'), ('S06', 'confirmed'), ('S07', 'voided')]:
            value = self.value(scene, 'get_handover_destination')['data']['handovers'][0]
            self.assertEqual(value['status'], state)
            self.assertEqual(value['institution_alias'], tools.ALIASES['DEMO-I01'])
            self.assertEqual(value['confirmed_at'] is None, scene == 'S05')
            self.assertFalse(value['task_basis_stale'])
        empty = self.value('S04', 'get_handover_destination')
        self.assertEqual(empty['data']['handovers'], [])
        self.assertEqual(empty['data']['closures'], [])
        self.assertEqual({r['record_kind'] for r in empty['citations']}, {'event'})

    def test_no_private_text_or_source_payload_export(self):
        text = json.dumps([self.value(scene, name) for scene in self.ids for name in tools.TOOLS], ensure_ascii=False)
        for private in ['合成交接方', '合成接收方', '合成回执编号', '合成东门巡护点', '合成疑似受伤鸟类',
                        'institution_name', 'evidence_ref', 'fields_json', 'source', 'note', 'reported_by', 'raw_text']:
            self.assertNotIn('"' + private + '"' if private.isascii() else private, text)

    def test_citations_are_bound_and_field_specific(self):
        result = self.value('S06', 'get_handover_destination')
        for ref in result['citations']:
            self.assertEqual(ref['request_id'], 'TEST35')
            self.assertEqual(ref['object_id'], self.ids['S06'])
            self.assertEqual(ref['domain'], 'rescue')
            self.assertEqual(ref['tool_result_id'], 'T1')
            self.assertTrue(set(ref['field_paths']) <= set(result['data']))
            self.assertNotIn(ref['record_kind'], {'task', 'task_action', 'fact_review'})

    def test_bad_tools_arguments_and_ids_rejected_before_read(self):
        with patch.object(tools, 'checked_snapshot', side_effect=AssertionError('no read')):
            for name, args, rid in [('get_event_facts', {'object_id': 'E999999'}, 'T1'),
                                     ('get_conflict_progress', {}, 'T1'), ('confirm_handover', {}, 'T1'),
                                     ('get_event_facts', [], 'T1'), ('get_event_facts', {}, 'T0')]:
                self.assertCode('TOOL_REJECTED', lambda: tools.invoke_tool(None, name, args, rid))
            self.assertCode('SCOPE_REQUIRED', lambda: tools.bind_scope(self.db, 'O000001', 'REQ', self.root))
            self.assertCode('REQUEST_ID_INVALID', lambda: tools.bind_scope(self.db, self.ids['S01'], 'bad /', self.root))

    def test_unknown_object_rejected_before_sqlite_open(self):
        with patch.object(tools, 'readonly', side_effect=AssertionError('no read')):
            self.assertCode('SCOPE_MISMATCH', lambda: tools.bind_scope(self.db, 'E999999', 'REQ', self.root))

    def test_path_missing_and_old_sandbox_rejected(self):
        outside = self.root.parent / 'must-not-create-rescue35.sqlite3'
        self.assertCode('SYNTHETIC_INVALID', lambda: tools.bind_scope(outside, self.ids['S01'], 'REQ', self.root))
        self.assertFalse(outside.exists())
        old = sandbox.create_sandbox(root=self.root)
        self.assertCode('SYNTHETIC_INVALID', lambda: self.scope(db=old))
        missing = self.root / 'missing' / 'rescue.sqlite3'
        self.assertCode('SYNTHETIC_INVALID', lambda: self.scope(db=missing))
        self.assertFalse(missing.exists())

    def test_readonly_uri_refuses_writes(self):
        with tools.readonly(self.db) as con:
            with self.assertRaises(sqlite3.OperationalError):
                con.execute("UPDATE events SET description='no'")

    def test_changed_rows_schema_and_manifest_rejected(self):
        for fault in ['row', 'schema', 'manifest']:
            db = self.fresh()
            with connect(db) as con:
                if fault == 'row':
                    con.execute("UPDATE events SET description='changed' WHERE id=1")
                elif fault == 'schema':
                    con.execute('CREATE TABLE extra(id INTEGER)')
                else:
                    con.execute("UPDATE synthetic_manifest SET payload_json='{}'")
            self.assertCode('SYNTHETIC_INVALID', lambda: self.scope(db=db))

    def test_marker_alias_and_duplicate_keys_rejected(self):
        for fault in ['alias', 'duplicate']:
            db = self.fresh()
            path = db.parent / 'tools-manifest.json'
            if fault == 'alias':
                marker = json.loads(path.read_text(encoding='utf-8'))
                marker['aliases']['DEMO-I01'] = 'uncontrolled'
                path.write_text(json.dumps(marker), encoding='utf-8')
            else:
                path.write_text('{"version":1,"version":2}', encoding='utf-8')
            self.assertCode('SYNTHETIC_INVALID', lambda: self.scope(db=db))

    def test_task_basis_staleness_independent_of_event(self):
        db = self.fresh()
        with connect(db) as con:
            con.execute('UPDATE tasks SET record_version=record_version+1 WHERE id=(SELECT task_id FROM handovers WHERE event_id=6)')
        self.reseal_fault(db)
        result = tools.invoke_tool(self.scope('S06', db=db), 'get_handover_destination', {}, 'T1')
        self.assertTrue(result['data']['handovers'][0]['task_basis_stale'])
        self.assertFalse(result['data']['handovers'][0]['facts_stale'])

    def test_typed_projection_rejects_bool_unknown_enum_and_cross_event_relation(self):
        for fault in ['bool', 'enum', 'relation', 'institution']:
            db = self.fresh()
            with connect(db) as con:
                if fault == 'enum':
                    con.execute('PRAGMA ignore_check_constraints=ON')
                    con.execute("UPDATE handovers SET status='made_up' WHERE event_id=6")
                elif fault == 'relation':
                    con.execute('UPDATE handovers SET task_id=(SELECT id FROM tasks WHERE event_id=4) WHERE event_id=6')
                else:
                    fields = json.loads(con.execute('SELECT fields_json FROM handovers WHERE event_id=6').fetchone()[0])
                    fields['quantity' if fault == 'bool' else 'institution_id'] = True if fault == 'bool' else 'UNKNOWN'
                    con.execute('UPDATE handovers SET fields_json=? WHERE event_id=6', (json.dumps(fields),))
            self.reseal_fault(db)
            self.assertCode('SYNTHETIC_INVALID', lambda: self.scope('S06', db=db))

    def test_fresh_post_read_transaction_catches_edit(self):
        db = self.fresh()
        scope = self.scope(db=db)
        original_validate = tools.validate_current
        calls = [0]
        def validate(scope):
            result = original_validate(scope)
            calls[0] += 1
            if calls[0] == 1:
                with connect(db) as con:
                    con.execute("UPDATE events SET description='changed' WHERE id=1")
            return result
        with patch.object(tools, 'validate_current', side_effect=validate):
            self.assertCode('SYNTHETIC_INVALID', lambda: tools.invoke_tool(scope, 'get_event_facts', {}, 'T1'))
        self.assertEqual(calls[0], 1)

    def test_resealed_changes_and_configuration_invalidate_old_scope(self):
        db = self.fresh()
        scope = self.scope(db=db)
        with connect(db) as con:
            con.execute("UPDATE events SET description='host changed' WHERE id=1")
        self.reseal_fault(db)
        self.assertCode('CONTEXT_STALE', lambda: tools.validate_current(scope))
        with patch.object(tools, 'VERSION', 'new-version'):
            self.assertCode('SYNTHETIC_INVALID', lambda: tools.validate_current(self.scope()))


if __name__ == '__main__':
    unittest.main()
