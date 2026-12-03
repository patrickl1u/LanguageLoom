"""Tests for corpus example scoring."""

from __future__ import annotations

import unittest

from anki_builder_app.content.corpora.models import Example
from anki_builder_app.content.corpora.scoring import (
    score_chinese_only_example,
    score_example,
    valid_term_occurrences,
)


class CorpusScoringTests(unittest.TestCase):
    def test_valid_term_occurrences_blocks_known_false_positive(self) -> None:
        self.assertEqual(valid_term_occurrences("他回顾客人的意见。", "回顾"), 0)
        self.assertEqual(valid_term_occurrences("他认真回顾过去。", "回顾"), 1)

    def test_score_example_rejects_artifacts_and_short_text(self) -> None:
        self.assertIsNone(score_example(_example("請看 https://example.test 認同。"), "認同"))
        self.assertIsNone(score_example(_example("認同。"), "認同"))

    def test_chinese_only_score_rejects_ascii_heavy_rows(self) -> None:
        self.assertIsNone(score_chinese_only_example(_example("認同 ABC123 DEF456 認同。"), "認同"))

    def test_score_example_returns_normalized_candidate(self) -> None:
        result = score_example(_example("  我們都認同這個務實的做法。  "), "認同")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.zh, "我們都認同這個務實的做法。")
        self.assertIn("single target occurrence", result.reasons)


def _example(zh: str) -> Example:
    return Example(zh=zh, en="example", source="test", ref="1")


if __name__ == "__main__":
    unittest.main()
