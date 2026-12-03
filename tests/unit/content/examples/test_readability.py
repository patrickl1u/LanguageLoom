"""Chinese difficulty ranking is a preference over valid examples, not a gate."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import FrequencyLookupResult


class _Frequencies:
    def __init__(self, counts: dict[str, int] | None = None, unavailable: bool = False) -> None:
        self.counts = counts or {}
        self.unavailable = unavailable
        self.requests = []

    def frequencies(self, terms: object, *, deadline_monotonic: float) -> FrequencyLookupResult:
        self.requests.append((tuple(terms), deadline_monotonic))
        return FrequencyLookupResult(
            counts=self.counts,
            unavailable_reason="offline" if self.unavailable else "",
        )


class ChineseReadabilityTests(unittest.TestCase):
    def test_short_complete_example_precedes_literary_long_example(self) -> None:
        sentences = (
            "他心里忽然想起了很久以前那个难以忘怀的夜晚，也想起了她对所有人所表现出的包容。",
            "妈妈很包容孩子的错误。",
        )

        ranked = ChineseReadabilityRanker(_Frequencies()).rank(
            sentences, target_forms=("包容",), deadline_monotonic=float("inf")
        )

        self.assertEqual(ranked[0].sentence, sentences[1])
        self.assertTrue(ranked[0].beginner_fit)
        self.assertFalse(ranked[1].beginner_fit)

    def test_unavailable_frequency_preserves_structural_preference(self) -> None:
        sentences = ("妈妈很包容孩子的错误。", "妈妈非常非常包容孩子的错误。")
        ranked = ChineseReadabilityRanker(_Frequencies(unavailable=True)).rank(
            sentences, target_forms=("包容",), deadline_monotonic=float("inf")
        )
        self.assertEqual({item.sentence for item in ranked}, set(sentences))
        self.assertEqual(ranked[0].familiarity, 0.0)

    def test_short_complete_sentences_win_equal_frequency_ties_in_both_scripts(self) -> None:
        for short, long in (
            ("我每天都喝粥。", "我每天早上都會坐在餐桌旁邊慢慢喝粥。"),
            ("我每天都喝粥。", "我每天早上都会坐在餐桌旁边慢慢喝粥。"),
        ):
            with self.subTest(long=long):
                ranked = ChineseReadabilityRanker(_Frequencies()).rank(
                    (long, short), target_forms=("粥",), deadline_monotonic=float("inf")
                )
                self.assertEqual(ranked[0].sentence, short)
                self.assertTrue(ranked[0].beginner_fit)

    def test_one_deduplicated_request_is_capped_by_budget_and_one_second(self) -> None:
        for budget, expected in ((110.0, 101.0), (100.25, 100.25)):
            with self.subTest(budget=budget):
                frequencies = _Frequencies()
                with patch("anki_builder_app.content.examples.readability.time.monotonic", return_value=100.0):
                    ChineseReadabilityRanker(frequencies).rank(
                        ("我每天都喝粥。", "我每天都喝粥。"),
                        target_forms=("粥",), deadline_monotonic=budget,
                    )
                self.assertEqual(len(frequencies.requests), 1)
                terms, deadline = frequencies.requests[0]
                self.assertEqual(len(terms), len(set(terms)))
                self.assertNotIn("粥", terms)
                self.assertEqual(deadline, expected)

    def test_empty_or_expired_batch_does_not_request_frequencies(self) -> None:
        for sentences, deadline in (((), 110.0), (("我每天都喝粥。",), 100.0)):
            with self.subTest(sentences=sentences):
                frequencies = _Frequencies()
                with patch("anki_builder_app.content.examples.readability.time.monotonic", return_value=100.0):
                    result = ChineseReadabilityRanker(frequencies).rank(
                        sentences, target_forms=("粥",), deadline_monotonic=deadline
                    )
                self.assertEqual(frequencies.requests, [])
                self.assertEqual(len(result), len(sentences))


if __name__ == "__main__":
    unittest.main()
