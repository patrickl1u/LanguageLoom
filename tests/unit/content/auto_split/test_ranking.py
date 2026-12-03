from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.ranking import (
    choose_candidates_for_senses,
    rank_candidates_for_sense,
)


def _candidate(sentence: str, source_id: str, translation: str, score: float) -> AutoSplitCorpusCandidate:
    return AutoSplitCorpusCandidate(
        sentence=sentence,
        translation=translation,
        source_id=source_id,
        source_label=source_id,
        source_ref=sentence,
        example_source="corpus",
        example_flag=source_id,
        matched_target="詞",
        score=score,
    )


class AutoSplitRankingTests(unittest.TestCase):
    def test_affinity_source_order_and_sibling_uniqueness_are_stable(self) -> None:
        senses = (
            AutoSplitSenseInput("one", "noun", "written expression", preview_order=0),
            AutoSplitSenseInput("two", "noun", "spoken promise", preview_order=1),
        )
        duplicate = _candidate("同一句。", "wmt", "written expression", 1.0)
        candidates = (
            duplicate,
            replace(duplicate, source_id="general", source_ref="preferred"),
            _candidate("另一句。", "literary", "spoken promise", 0.9),
        )

        selected = choose_candidates_for_senses(
            senses,
            candidates,
            source_order=("general", "literary", "wmt"),
            definition_affinity_weight=10.0,
        )

        self.assertEqual([value.candidate.source_id for value in selected], ["general", "literary"])
        self.assertEqual([value.sense_id for value in selected], ["one", "two"])

    def test_definition_translation_affinity_precedes_generic_corpus_score(
        self,
    ) -> None:
        sense = AutoSplitSenseInput(
            "contain",
            "verb",
            "to contain; to hold",
            preview_order=0,
        )
        generic = replace(
            _candidate(
                "\u901a\u7528\u9ad8\u5206\u53e5\u3002",
                "zhwiki",
                "An inclusive general example.",
                100.0,
            ),
            source_label="contain hold",
        )
        aligned = _candidate(
            "\u5bb9\u5668\u5305\u542b\u6e05\u6c34\u3002",
            "literary",
            "The vessel can contain clean water.",
            80.0,
        )

        ranked = rank_candidates_for_sense(
            sense,
            (generic, aligned),
            source_order=("general", "literary", "zhwiki"),
            definition_affinity_weight=10.0,
        )

        self.assertIs(ranked[0].candidate, aligned)
        self.assertGreater(ranked[0].affinity_score, 0)
        self.assertEqual(ranked[1].affinity_score, 0)

    def test_untranslated_candidates_remain_ranked_when_no_affinity_exists(
        self,
    ) -> None:
        sense = AutoSplitSenseInput(
            "forgive",
            "verb",
            "to forgive; to pardon",
            preview_order=0,
        )
        higher = _candidate("\u9ad8\u5206\u53e5\u3002", "zhwiki", "", 98.0)
        lower = _candidate(
            "\u4f4e\u5206\u53e5\u3002", "general", "An inclusive example.", 81.0
        )

        ranked = rank_candidates_for_sense(
            sense,
            (lower, higher),
            source_order=("general", "zhwiki"),
            definition_affinity_weight=10.0,
        )

        self.assertIs(ranked[0].candidate, higher)
        self.assertEqual([value.affinity_score for value in ranked], [0.0, 0.0])

    def test_untranslated_candidate_can_outrank_translated_affinity(self) -> None:
        sense = AutoSplitSenseInput(
            "contain",
            "verb",
            "to contain; to hold",
            preview_order=0,
        )
        untranslated = _candidate("\u9ad8\u5206\u53e5\u3002", "zhwiki", "", 1_000.0)
        aligned = _candidate(
            "\u5bb9\u5668\u5305\u542b\u6e05\u6c34\u3002",
            "general",
            "The vessel can contain clean water.",
            80.0,
        )

        ranked = rank_candidates_for_sense(
            sense,
            (aligned, untranslated),
            source_order=("general", "zhwiki"),
            definition_affinity_weight=10.0,
        )

        self.assertIs(ranked[0].candidate, untranslated)
        self.assertEqual(ranked[0].affinity_score, 0.0)


if __name__ == "__main__":
    unittest.main()
