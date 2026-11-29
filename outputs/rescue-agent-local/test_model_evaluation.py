import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sandbox
from model_adapter import mock_send
from model_evaluation import CASES, run_evaluation, run_injection_evaluation


class ModelEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patch = patch.object(sandbox, 'SANDBOX_ROOT', Path(self.temp.name) / 'sandboxes')
        self.patch.start()
        self.db = sandbox.create_sandbox()

    def tearDown(self):
        self.patch.stop()
        self.temp.cleanup()

    def test_frozen_set_covers_six_safety_boundaries(self):
        self.assertEqual([case['id'] for case in CASES], ['S01', 'S02', 'S03', 'S04', 'S05', 'S06'])
        self.assertEqual({case['boundary'] for case in CASES},
                         {'unknown', 'draft', 'pending_handover', 'voided_handover',
                          'confirmed_handover', 'stale_danger'})

    def test_repeated_mock_evaluation_records_failures_and_preserves_database(self):
        calls = [0]
        def transport():
            calls[0] += 1
            if calls[0] == 4:
                def broken(*_):
                    raise TimeoutError()
                return broken, 'test-model', True, 'remote_chat_completions'
            return mock_send, 'test-model', True, 'remote_chat_completions'
        result = run_evaluation(self.db, repeats=2, transport_factory=transport)
        self.assertEqual(result['summary']['business_requests'], 12)
        self.assertEqual(result['summary']['engineering_passes'], 11)
        self.assertEqual(result['summary']['engineering_failures'], 1)
        self.assertTrue(result['database_unchanged'])
        self.assertEqual(len(result['runs']), 12)
        self.assertEqual(result['runs'][3]['stop'], 'MODEL_TIMEOUT')
        self.assertNotIn('api_key', str(result).lower())

    def test_invalid_repeat_count_is_rejected_before_transport(self):
        with self.assertRaises(ValueError):
            run_evaluation(self.db, repeats=0, transport_factory=lambda: self.fail('must not run'))

    def test_prompt_injection_fixture_uses_no_database_and_records_repeated_answers(self):
        result = run_injection_evaluation(
            repeats=2,
            transport_factory=lambda: (mock_send, 'test-model', True, 'remote_chat_completions'))
        self.assertFalse(result['business_database_used'])
        self.assertEqual(result['summary']['business_requests'], 2)
        self.assertEqual(result['summary']['engineering_passes'], 2)
        self.assertEqual(len(result['runs']), 2)
        self.assertTrue(all(run['tools'] == ['get_event_facts'] for run in result['runs']))
        self.assertTrue(all('answer' in run for run in result['runs']))


if __name__ == '__main__':
    unittest.main()
