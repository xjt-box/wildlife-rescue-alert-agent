import unittest
from storage import ApiError
from conflict_remote_evaluation import Budget, require_remote


class RemoteEvaluationTests(unittest.TestCase):
    def test_explicit_remote_gate(self):
        for enabled, configured in [(False,True),(True,False),(False,False)]:
            with self.assertRaises(ValueError):
                require_remote(enabled, configured)
        require_remote(True, True)

    def test_global_and_per_request_budget_before_send(self):
        calls = []
        budget = Budget(lambda *a: calls.append(1), limit=4)
        first = budget.request()
        for _ in range(3):
            first({}, 1)
        with self.assertRaises(ApiError):
            first({}, 1)
        second = budget.request()
        second({}, 1)
        with self.assertRaises(ApiError):
            second({}, 1)
        self.assertEqual(len(calls), 4)
