"""Artificial load validates bounds, never real-model performance."""

import unittest

from scripts.benchmark_beginner_review import benchmark


class BenchmarkBeginnerReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_two_five_and_overload_report_queue_separately_and_leave_no_work(
        self,
    ):
        report = await benchmark()
        self.assertEqual(report["real_model_performance"], "unmeasured")
        for row in report["normal"]:
            users = row["users"]
            self.assertEqual(row["completed"], min(users, 8))
            self.assertEqual(row["overloaded"], max(0, users - 8))
            self.assertLessEqual(row["peak_active"], 2)
            self.assertEqual(
                row["start_order"], [f"request-{i}" for i in range(min(users, 8))]
            )
            self.assertTrue(all(value == 0 for value in row["cleanup"].values()))
            self.assertGreater(row["inference_p95_seconds"], 0)
            self.assertGreaterEqual(row["queue_p95_seconds"], 0)
        pressure = report["deadline_pressure"]
        self.assertEqual(pressure["timeouts"], 5)
        self.assertTrue(all(value == 0 for value in pressure["cleanup"].values()))
