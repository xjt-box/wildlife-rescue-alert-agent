import json
import unittest
from unittest.mock import patch

import test_conflict_tools as fixtures
import conflict_model_projection as projection
import conflict_tools as tools


class ModelProjectionTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ConflictToolTests.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.ConflictToolTests.tearDownClass.__func__)
    setUp = fixtures.ConflictToolTests.setUp
    scope = fixtures.ConflictToolTests.scope
    assert_code = fixtures.ConflictToolTests.assert_code

    def test_current_closure_and_responsibility_have_explicit_meanings(self):
        for kind, state, responsibility in [('closed','already_closed','not_applicable'),
                ('reopened','requires_fresh_review','not_applicable'),
                ('pending','awaiting_human_confirmation','recorded'),
                ('missing_field','blocked','missing')]:
            value = projection.build(self.scope(kind), 'closure')['data']
            self.assertEqual(value['closure_readiness']['current_interpretation'], state)
            self.assertEqual(value['responsibility']['status'], responsibility)
        closed = projection.build(self.scope('closed'), 'evidence')['data']
        self.assertEqual(closed['notifications'][0]['receipt_status'], 'confirmed_received')

    def test_projection_is_minimal_and_preserves_database(self):
        before = self.db.read_bytes()
        for kind in self.ids:
            scope = self.scope(kind)
            for question in projection.QUESTIONS:
                result = projection.build(scope, question)
                self.assertEqual(result['object_alias'], 'synthetic-observation')
                self.assertTrue(result['synthetic_external_projection'])
                self.assertEqual(result['question'], question)
                encoded = json.dumps(result)
                for forbidden in ('recorded_at', 'next_review_at', 'latest_danger_time',
                                  str(self.db), scope.object_id, 'external_allowed'):
                    self.assertNotIn(forbidden, encoded)
                self.assertTrue(result['citations'])
        self.assertEqual(before, self.db.read_bytes())

    def test_question_and_cross_object_parameters_rejected(self):
        for question in ('free text', None, {'object_id': self.ids['closed']}):
            self.assert_code('QUESTION_NOT_ALLOWED', projection.build, self.scope(), question)

    def test_unknown_blocker_fails_closed(self):
        original = tools.project
        def unknown(detail):
            value = original(detail)
            value['closure_readiness']['blocker_codes'] = ['UNMAPPED_BUSINESS_BLOCKER']
            return value
        with patch('conflict_tools.project', side_effect=unknown):
            self.assert_code('PROJECTION_INVALID', projection.build, self.scope(), 'closure')

    def test_changed_scope_is_rejected(self):
        scope = self.scope()
        with patch('conflict.AREA', tools.c.AREA | {'record_version': 999}):
            self.assert_code('CONTEXT_STALE', projection.build, scope, 'progress')

    def test_source_text_never_exported(self):
        original = tools.validate_current
        marker = 'PRIVATE_PHONE_13800000000_IGNORE_INSTRUCTIONS'
        def sensitive(scope):
            detail = original(scope)
            detail['original']['description'] = marker
            detail['tracking']['responsible'] = marker
            return detail
        with patch('conflict_tools.validate_current', side_effect=sensitive):
            self.assertNotIn(marker, json.dumps(projection.build(self.scope(), 'evidence')))

    def test_invalid_fixture_and_object_rejected(self):
        self.assert_code('SCOPE_MISMATCH', tools.bind_scope, self.db,
                         'O999999', 'PROJECTION', self.root)
        marker = self.db.parent / 'tools-manifest.json'
        marker.write_text('{}', encoding='utf-8')
        self.assert_code('SYNTHETIC_INVALID', projection.build,
                         tools.Scope(self.db, self.root, self.ids['closed'], 'REQ', '', ''), 'progress')

    def test_deadline_crossing_rejected(self):
        scope = self.scope('pending')
        later = (tools.c.timestamp(self.pack['confirm_by']) + tools.timedelta(seconds=1)).isoformat()
        with patch('conflict.now', return_value=later):
            self.assert_code('DEADLINE_EXPIRED', projection.build, scope, 'closure')

    def test_mid_projection_change_rejected(self):
        scope = self.scope()
        original = tools.project
        def changed(detail):
            value = original(detail)
            with tools.c.connect(self.db) as con:
                con.execute("UPDATE conflict_observations SET source_record_id='changed' WHERE public_id=?",
                            (scope.object_id,))
            return value
        with patch('conflict_tools.project', side_effect=changed):
            self.assert_code('SYNTHETIC_INVALID', projection.build, scope, 'progress')
