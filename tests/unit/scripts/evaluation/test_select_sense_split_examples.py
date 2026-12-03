"""Tests for contextual rating selection over sense-split candidates."""

from __future__ import annotations

import unittest

from scripts.evaluation.select_sense_split_examples import select_examples_from_ratings


class SenseSplitRatingSelectorTests(unittest.TestCase):
    def test_selects_best_accepted_candidate_per_sense(self) -> None:
        preview = [
            {
                "term": "word",
                "traditional": "word",
                "simplified": "",
                "bundles": [
                    {
                        "current_note_key": "word-key",
                        "pos": "Noun",
                        "pinyin": "word",
                        "proposed": [
                            {
                                "sense_index": 1,
                                "definition": "first meaning",
                                "decision": "review",
                                "chosen_example": {"zh": "shared example", "source": "src"},
                            },
                            {
                                "sense_index": 2,
                                "definition": "second meaning",
                                "decision": "review",
                                "chosen_example": {"zh": "shared example", "source": "src"},
                            },
                            {
                                "sense_index": 3,
                                "definition": "dropped meaning",
                                "decision": "drop",
                                "chosen_example": None,
                            },
                        ],
                    }
                ],
            }
        ]
        ratings = [
            rating_record("word-key", "shared example", "src", best=1, matched=[1], source_senses=[1, 2]),
            rating_record("word-key", "sense two example", "src", best=2, matched=[2], source_senses=[2]),
        ]

        report = select_examples_from_ratings(preview, ratings)
        proposed = report["entries"][0]["bundles"][0]["proposed"]

        self.assertEqual(report["summary"]["selected"], 2)
        self.assertEqual(report["summary"]["dropped"], 1)
        self.assertEqual(report["summary"]["original_selected"], 1)
        self.assertEqual(report["summary"]["original_maps_elsewhere"], 1)
        self.assertEqual(proposed[0]["selected_example"]["zh"], "shared example")
        self.assertEqual(proposed[1]["selected_example"]["zh"], "sense two example")
        self.assertEqual(proposed[2]["status"], "dropped")
        self.assertEqual(proposed[1]["original_rating_status"]["status"], "original_maps_elsewhere")
        self.assertEqual(proposed[1]["original_rating_status"]["best_sense_index"], 1)

    def test_reports_no_accepted_candidate(self) -> None:
        preview = [
            {
                "term": "word",
                "bundles": [
                    {
                        "current_note_key": "word-key",
                        "pos": "Noun",
                        "pinyin": "word",
                        "proposed": [
                            {
                                "sense_index": 1,
                                "definition": "first meaning",
                                "decision": "review",
                                "chosen_example": {"zh": "bad example", "source": "src"},
                            }
                        ],
                    }
                ],
            }
        ]
        ratings = [
            rating_record(
                "word-key",
                "bad example",
                "src",
                best=None,
                matched=[],
                decision="reject",
                source_senses=[1],
            )
        ]

        report = select_examples_from_ratings(preview, ratings)
        proposed = report["entries"][0]["bundles"][0]["proposed"][0]

        self.assertEqual(report["summary"]["no_accepted_candidate"], 1)
        self.assertEqual(report["summary"]["original_rejected"], 1)
        self.assertEqual(proposed["status"], "no_accepted_candidate")
        self.assertIsNone(proposed["selected_example"])
        self.assertEqual(proposed["original_rating_status"]["status"], "original_rejected")

    def test_skips_unrated_bundles_by_default(self) -> None:
        preview = [
            {
                "term": "word",
                "bundles": [
                    {
                        "current_note_key": "word-key",
                        "pos": "Noun",
                        "pinyin": "word",
                        "proposed": [
                            {"sense_index": 1, "definition": "first", "decision": "review"},
                        ],
                    }
                ],
            }
        ]

        skipped = select_examples_from_ratings(preview, [])
        included = select_examples_from_ratings(preview, [], include_unrated=True)

        self.assertEqual(skipped["entries"], [])
        self.assertEqual(included["summary"]["unrated"], 1)
        self.assertEqual(included["entries"][0]["bundles"][0]["proposed"][0]["status"], "unrated")


def rating_record(
    note_key: str,
    zh: str,
    source: str,
    *,
    best: int | None,
    matched: list[int],
    decision: str = "accept",
    source_senses: list[int] | None = None,
) -> dict:
    return {
        "task": {
            "task_id": zh.replace(" ", "-"),
            "current_note_key": note_key,
            "candidate": {
                "zh": zh,
                "source": source,
                "score": 90.0,
                "rank_score": 90.0,
            },
            "source_sense_indices": source_senses or [],
            "source_kinds": ["strict"],
        },
        "rating": {
            "decision": decision,
            "confidence": 0.95 if decision == "accept" else 0.0,
            "sense_score": 0.95 if decision == "accept" else 0.0,
            "pos_score": 1.0 if decision == "accept" else 1.0,
            "usefulness_score": 0.95 if decision == "accept" else 0.0,
            "matched_sense_indices": matched,
            "best_sense_index": best,
            "reason": "reason",
        },
    }


if __name__ == "__main__":
    unittest.main()
