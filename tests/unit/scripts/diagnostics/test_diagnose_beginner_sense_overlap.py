"""Sense-collision diagnostics must stay bound to the frozen evaluation."""

from copy import deepcopy
import unittest

from scripts.beginner_example_selector import digest
from scripts.diagnostics.diagnose_beginner_sense_overlap import diagnose


class SenseOverlapDiagnosticTests(unittest.TestCase):
    def test_same_word_distinct_senses_expose_identical_lists(self):
        capture = {"cases": [
            {"id": "buddhist", "forms": ["净土", "淨土"], "pos": "Noun",
             "sense": "Buddhist Pure Land", "split": "development"},
            {"id": "figurative", "forms": ["淨土", "净土"], "pos": "Noun",
             "sense": "peaceful place", "split": "development"},
            {"id": "other", "forms": ["苹果"], "pos": "Noun",
             "sense": "fruit", "split": "development"},
        ]}
        evaluation = {"capture_sha256": digest(capture), "cases": [
            {"id": case["id"], "selection": {
                "old_beginner": {"selected_ids": ["a", "b"]},
                "beginner": {"selected_ids": ["a", "b"]},
            }} for case in capture["cases"]
        ]}

        report = diagnose(capture, evaluation)

        self.assertEqual(len(report["pairs"]), 1)
        pair = report["pairs"][0]
        self.assertEqual(pair["case_ids"], ["buddhist", "figurative"])
        self.assertEqual(pair["variants"]["beginner"]["shared_choices"], 2)
        self.assertTrue(pair["variants"]["beginner"]["identical_order"])
        self.assertEqual(report["capture_sha256"], digest(capture))
        self.assertEqual(report["evaluation_sha256"], digest(evaluation))

        stale = deepcopy(evaluation)
        stale["capture_sha256"] = "stale"
        with self.assertRaisesRegex(ValueError, "exact capture"):
            diagnose(capture, stale)

    def test_different_split_or_pos_does_not_imply_a_sense_collision(self):
        capture = {"cases": [
            {"id": "a", "forms": ["学习"], "pos": "Verb",
             "sense": "learn", "split": "development"},
            {"id": "b", "forms": ["学习"], "pos": "Noun",
             "sense": "study", "split": "development"},
            {"id": "c", "forms": ["学习"], "pos": "Verb",
             "sense": "study", "split": "heldout"},
        ]}
        evaluation = {"capture_sha256": digest(capture), "cases": [
            {"id": case["id"], "selection": {
                mode: {"selected_ids": ["a"]}
                for mode in ("old_beginner", "beginner")
            }} for case in capture["cases"]
        ]}
        self.assertEqual(diagnose(capture, evaluation)["pairs"], [])


if __name__ == "__main__":
    unittest.main()
