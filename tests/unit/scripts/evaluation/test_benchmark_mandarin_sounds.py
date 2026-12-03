"""Missing targets must count as misses, not disappear from ranking metrics."""

import unittest

from scripts.evaluation.benchmark_mandarin_sounds import (
    CASES,
    HELD_OUT_CASES,
    HARD_NEGATIVES,
    summarize,
    visible_metrics,
)


class SoundBenchmarkTests(unittest.TestCase):
    def test_missing_and_low_ranked_targets_stay_in_denominator(self):
        result = summarize([1, 5, 10, 20, None])
        self.assertEqual(result["recall_at_5"], 2 / 5)
        self.assertEqual(result["recall_at_10"], 3 / 5)
        self.assertAlmostEqual(result["mrr"], (1 + 1 / 5 + 1 / 10 + 1 / 20) / 5)

    def test_expected_rejections_do_not_count_as_positive_recall_misses(self):
        positive_pairs = {
            (heard, target) for _, heard, _, target in CASES + HELD_OUT_CASES
        }
        self.assertFalse(positive_pairs.intersection(HARD_NEGATIVES))

    def test_visible_metrics_measure_the_shortlist_not_all_candidate_rank(self):
        result = visible_metrics(
            [
                {"rank": 1, "visible_target_rank": None},
                {"rank": 7, "visible_target_rank": 4},
            ]
        )
        self.assertEqual(result["recall_at_5"], 0.5)
        self.assertEqual(result["mrr"], 0.125)
