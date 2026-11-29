import tempfile
import unittest
from pathlib import Path
import conflict_protocol_evaluation as evaluation


class ProtocolEvaluationTests(unittest.TestCase):
    def test_frozen_business_and_host_cases_have_actual_records(self):
        with tempfile.TemporaryDirectory() as temp:
            report = evaluation.evaluate(Path(temp))
        self.assertEqual(len(report['business']), 24)
        self.assertEqual({row['case_id'] for row in report['host']},
                         {'H01','H02','H03','H04','H05','H06'})
        for row in report['business'] + report['host']:
            self.assertTrue(row['passed'], row)
            self.assertEqual(row['database_before'], row['database_after'])
        self.assertEqual(report['remote_calls'], 0)
        self.assertEqual(report['semantic_model_review'], 'not_run')
