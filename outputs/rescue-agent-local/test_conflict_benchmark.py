import tempfile
import unittest
from pathlib import Path
import conflict_benchmark as benchmark
import conflict_model_projection as projection
import conflict_tools as tools


class BenchmarkTests(unittest.TestCase):
    def test_twelve_cases_prepare_expected_business_states(self):
        with tempfile.TemporaryDirectory() as temp:
            for case in benchmark.load_cases():
                with self.subTest(case=case['id']):
                    prepared = benchmark.prepare(case, Path(temp))
                    with prepared['time_context']():
                        scope = tools.bind_scope(prepared['db'], prepared['object_id'], case['id'], Path(temp))
                        before = prepared['db'].read_bytes()
                        value = projection.build(scope, case['question'])
                        benchmark.check_state(case['id'], value)
                        self.assertEqual(before, prepared['db'].read_bytes())
                        if case['id'] in {'C07', 'C08', 'C09'}:
                            row = value['data']['notifications'][0]
                            self.assertEqual(row['status'], {'C07':'failed','C08':'unknown','C09':'delivered'}[case['id']])
                            self.assertFalse(row['received_confirmed'])
