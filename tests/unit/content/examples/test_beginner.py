"""Beginner preferences preserve fallback evidence and never claim semantics."""

from dataclasses import dataclass, replace
import unittest
from unittest.mock import patch

from anki_builder_app.content.examples.beginner import (
    BeginnerExamplePolicy,
    ChineseBeginnerExampleRanker,
    INITIAL_BEGINNER_POLICY,
)
from anki_builder_app.languages.chinese.script import to_simplified
from tests.unit.content.examples.test_readability import _Frequencies


@dataclass(frozen=True)
class Candidate:
    text: str
    translation: str = "An example."
    ref: str = "bwb:1"


class BeginnerRankerTests(unittest.TestCase):
    def rank(
        self, rows, counts=None, policy=INITIAL_BEGINNER_POLICY, unavailable=False
    ):
        return ChineseBeginnerExampleRanker(
            _Frequencies(counts, unavailable), to_simplified, policy
        ).rank(rows, target_forms=("学习", "學習"), deadline_monotonic=float("inf"))

    def test_hard_surrounding_vocabulary_is_not_hidden_by_common_words(self):
        rows = [Candidate("我每天学习玄牝和罡炁。"), Candidate("我每天学习中文。")]
        ranked = self.rank(
            rows, {"我": 10000, "每天": 10000, "和": 10000, "中文": 5000}
        )
        self.assertEqual(ranked[0].original_index, 1)
        self.assertGreater(ranked[1].missing_words, ranked[0].missing_words)

    def test_target_spans_are_removed_before_segmentation_and_script_normalized(self):
        frequencies = _Frequencies({"我": 100, "每天": 100})
        rows = [Candidate("我每天學習。"), Candidate("我每天学习。")]
        with patch(
            "anki_builder_app.content.examples.beginner.time.monotonic",
            return_value=100,
        ):
            ranked = ChineseBeginnerExampleRanker(
                frequencies, to_simplified, INITIAL_BEGINNER_POLICY
            ).rank(rows, target_forms=("學習",), deadline_monotonic=100.5)
        terms, deadline = frequencies.requests[0]
        self.assertEqual(set(terms), {"我", "每天"})
        self.assertEqual(deadline, 100.5)
        self.assertEqual(ranked[0].score, ranked[1].score)
        self.assertEqual(rows[0].text, "我每天學習。")

    def test_separated_target_masks_only_lexical_parts_and_keeps_insertion(self):
        frequency = _Frequencies({"我": 100, "两次": 100})
        rows = [Candidate("我刷兩次牙。")]
        ChineseBeginnerExampleRanker(frequency, to_simplified, INITIAL_BEGINNER_POLICY).rank(
            rows, target_forms=("刷牙",), deadline_monotonic=float("inf"),
        )
        terms, _ = frequency.requests[0]
        self.assertNotIn("刷", terms)
        self.assertNotIn("牙", terms)
        self.assertTrue(any("两" in term for term in terms))
        self.assertEqual(rows[0].text, "我刷兩次牙。")

    def test_large_corpus_counts_keep_surrounding_vocabulary_distinctions(self):
        ranked = self.rank(
            [Candidate("我学习天文。"), Candidate("我学习中文。")],
            {"我": 70_000_000, "天文": 20_000, "中文": 500_000},
        )
        self.assertEqual(ranked[0].original_index, 1)
        self.assertGreater(ranked[0].score, ranked[1].score)

    def test_corpus_bonus_breaks_comparable_ties_but_cannot_rescue_broken_sentences(
        self,
    ):
        policy = replace(
            INITIAL_BEGINNER_POLICY,
            corpus_weight=0.1,
            corpus_priors=(("bwb", 1), ("unpc", 0)),
        )
        rows = [
            Candidate("我每天学习。", ref="unpc:1"),
            Candidate("我每天学习。", ref="bwb:1"),
            Candidate("“我每天学习。", ref="bwb:2"),
        ]
        ranked = self.rank(rows, policy=policy, unavailable=True)
        self.assertEqual([x.original_index for x in ranked], [1, 0, 2])
        self.assertEqual(len(ranked), len(rows))
        harder = [
            Candidate("我每天学习很难很难很难很难很难很难很难很难很难很难很难的知识。"),
            rows[0],
        ]
        self.assertEqual(
            self.rank(harder, policy=policy, unavailable=True)[0].original_index, 1
        )

    def test_complete_dialogue_questions_and_religious_terms_are_not_defects(self):
        rows = [
            Candidate(x)
            for x in (
                "“我每天学习。”",
                "你想学习吗？",
                "他每天学习佛教。",
                "他在博客上学习中文。",
            )
        ]
        self.assertTrue(
            all(not x.clear_defect for x in self.rank(rows, unavailable=True))
        )

    def test_unavailable_frequency_omits_feature_for_every_candidate(self):
        rows = [Candidate("我每天学习。"), Candidate("你每天学习。")]
        ranked = self.rank(rows, unavailable=True)
        self.assertEqual([x.original_index for x in ranked], [0, 1])
        self.assertTrue(all(x.missing_words is None for x in ranked))
        frequency = _Frequencies()
        ChineseBeginnerExampleRanker(
            frequency, to_simplified, INITIAL_BEGINNER_POLICY
        ).rank(rows, target_forms=("学习",), deadline_monotonic=0)
        self.assertEqual(frequency.requests, [])

    def test_fallbacks_and_missing_translation_remain_ranked_without_semantic_claim(
        self,
    ):
        rows = [
            Candidate("我每天学习。", "This unrelated translation is fluent."),
            Candidate("学习："),
            Candidate("我每天学习。", ""),
        ]
        ranked = self.rank(rows, unavailable=True)
        self.assertEqual(len(ranked), 3)
        self.assertEqual(ranked[-1].original_index, 1)
        self.assertEqual(ranked[0].reasons, ())

    def test_context_does_not_rescue_a_very_hard_or_broken_example(self):
        rows = [Candidate("你想学习吗？"), Candidate("“我学习中文。"),
                Candidate("他雖然一直學習玄牝和罡炁的重要思想，卻始終無法理解那些與自己不同的複雜意見。")]
        result = self.rank(rows, {"你": 10000, "想": 10000, "吗": 10000})
        self.assertEqual(result[0].original_index, 0)
        self.assertEqual(result[-1].original_index, 1)
        self.assertEqual(len(result), 3)

    def test_policy_rejects_unbounded_or_nonfinite_preferences(self):
        for weight in (0.11, -0.1, float("nan"), float("inf")):
            with self.subTest(weight=weight), self.assertRaises(ValueError):
                BeginnerExamplePolicy(corpus_weight=weight)

    def test_large_translation_length_imbalance_is_a_preference_not_a_rejection(self):
        rows = [
            Candidate(
                "我学习。",
                "This is a very long account of a completely different event involving several people and a complicated sequence of actions.",
            ),
            Candidate("我学习。", "I study."),
        ]
        ranked = self.rank(rows, unavailable=True)
        self.assertEqual([item.original_index for item in ranked], [1, 0])
        self.assertFalse(ranked[1].clear_defect)
        self.assertIn("large bilingual length imbalance", ranked[1].reasons)
        self.assertNotIn("large bilingual length imbalance", ranked[0].reasons)
        self.assertEqual(len(ranked), len(rows))

    def test_missing_translation_and_short_idiomatic_expansion_are_not_length_mismatches(
        self,
    ):
        rows = [
            Candidate("我学习。", ""),
            Candidate("我学习。", "I spend my time studying."),
        ]
        for item in self.rank(rows, unavailable=True):
            self.assertNotIn("large bilingual length imbalance", item.reasons)


if __name__ == "__main__":
    unittest.main()
