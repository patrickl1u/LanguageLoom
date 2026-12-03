"""Tests for sense-level card splitting helpers."""

from __future__ import annotations

import unittest
from dataclasses import dataclass

from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    NearbyPosEvidence,
    SENSE_SPLIT_SKIPPED_POS_TAG,
    SENSE_SPLIT_SINGLE_TAG,
    SENSE_SPLIT_WILL_SPLIT_TAG,
    SenseExampleCandidate,
    build_sense_card_candidates,
    build_base_note_key,
    build_sense_note_key,
    canonical_note_key_identity,
    choose_examples_for_senses,
    definition_affinity,
    evaluate_sense_decisions,
    is_strict_sense_key,
    matching_note_keys,
    split_definition_senses,
    split_family_base_key,
    split_sense_index,
    strict_sibling_keys,
)


@dataclass(frozen=True)
class FakeScoredExample:
    zh: str
    en: str
    source: str
    score: float
    reasons: tuple[str, ...] = ()


class SenseSplitTests(unittest.TestCase):
    def test_kaikki_family_keys_preserve_aliases_and_separate_siblings(self) -> None:
        first = "粥␟␟character␟zhōu␟k1␟s1"
        second = "粥␟␟character␟zhōu␟k2␟s1"
        legacy = "粥␟␟character␟zhōu␟s1"
        alias = "粥␟粥␟character␟zhōu␟k1␟s1"
        base = "粥␟␟character␟zhōu␟k1"
        self.assertEqual(canonical_note_key_identity(alias), first)
        self.assertEqual(split_family_base_key(first), base)
        self.assertEqual(split_sense_index(first), 1)
        self.assertIsNone(split_sense_index(base))
        self.assertEqual(strict_sibling_keys((first, second, legacy), base), (first,))
        self.assertEqual(matching_note_keys((alias, second, legacy), (first,)), (alias,))

    def test_split_definition_senses_keeps_existing_list_order(self) -> None:
        senses = split_definition_senses(["effective; competent", "of help; useful", "effective; competent"])

        self.assertEqual([sense.sense_index for sense in senses], [1, 2])
        self.assertEqual([sense.definition for sense in senses], ["effective; competent", "of help; useful"])

    def test_split_definition_senses_parses_rendered_numbered_text(self) -> None:
        senses = split_definition_senses("1. effective; competent<br>2. of help; useful")

        self.assertEqual([sense.definition for sense in senses], ["effective; competent", "of help; useful"])

    def test_split_definition_senses_collapses_redundant_parenthetical_variants(self) -> None:
        senses = split_definition_senses(
            [
                "(military) guards",
                "(military) guards ; (military) guards (in the names of some elite military units)",
            ]
        )

        self.assertEqual([sense.definition for sense in senses], ["(military) guards"])

    def test_build_sense_card_candidates_previews_sense_note_keys(self) -> None:
        candidates = build_sense_card_candidates(
            current_note_key=NOTE_KEY_SEPARATOR.join(["\u5f97\u529b", "", "adj", "deli"]),
            traditional="\u5f97\u529b",
            simplified="",
            pos_key="adj",
            pinyin="deli",
            definitions=["effective; competent", "of help; useful"],
        )

        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[0].note_key, "\u5f97\u529b\u241f\u241fadj\u241fdeli\u241fs1")
        self.assertEqual(candidates[1].note_key, "\u5f97\u529b\u241f\u241fadj\u241fdeli\u241fs2")
        self.assertIn(SENSE_SPLIT_WILL_SPLIT_TAG, candidates[0].preview_tags)

    def test_single_sense_preview_uses_base_note_key(self) -> None:
        current_key = NOTE_KEY_SEPARATOR.join(["\u52d9\u5be6", "\u52a1\u5b9e", "verb", "wushi"])
        candidates = build_sense_card_candidates(
            current_note_key=current_key,
            traditional="\u52d9\u5be6",
            simplified="\u52a1\u5b9e",
            pos_key="verb",
            pinyin="wushi",
            definitions=["pragmatic; realistic"],
        )

        self.assertEqual(candidates[0].note_key, current_key)
        self.assertIn(SENSE_SPLIT_SINGLE_TAG, candidates[0].preview_tags)
        self.assertNotIn(SENSE_SPLIT_WILL_SPLIT_TAG, candidates[0].preview_tags)

    def test_build_sense_card_candidates_accepts_pre_split_senses(self) -> None:
        senses = split_definition_senses(["strong", "competent"])
        candidates = build_sense_card_candidates(
            current_note_key="\u5f97\u529b\u241f\u241fadj\u241fdeli",
            traditional="\u5f97\u529b",
            simplified="",
            pos_key="adj",
            pinyin="deli",
            senses=senses,
        )

        self.assertEqual(candidates[0].note_key, "\u5f97\u529b\u241f\u241fadj\u241fdeli\u241fs1")
        self.assertEqual(candidates[1].note_key, "\u5f97\u529b\u241f\u241fadj\u241fdeli\u241fs2")

    def test_strict_sense_note_key_helpers_parse_sibling_family(self) -> None:
        base_key = build_base_note_key(
            trad="\u8a8d\u540c",
            simp="\u8ba4\u540c",
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        first = build_sense_note_key(base_key, 1)
        second = build_sense_note_key(base_key, 2)

        self.assertEqual(first, base_key + "\u241fs1")
        self.assertEqual(split_sense_index(first), 1)
        self.assertTrue(is_strict_sense_key(second))
        self.assertEqual(split_family_base_key(second), base_key)
        self.assertEqual(strict_sibling_keys((second, base_key, first), base_key), (first, second))
        self.assertIsNone(split_sense_index(base_key + "\u241f1"))

    def test_legacy_pos_aliases_share_identity_and_sibling_family(self) -> None:
        canonical_base = build_base_note_key(
            trad="\u8a5e",
            simp="\u8a5e",
            pos_key="proper-noun",
            pinyin="ci2",
        )
        legacy_base = NOTE_KEY_SEPARATOR.join(
            ("\u8a5e", "", "proper_noun", "ci2")
        )
        legacy_sibling = build_sense_note_key(legacy_base, 3)

        self.assertEqual(
            canonical_note_key_identity(canonical_base),
            canonical_note_key_identity(legacy_base),
        )
        self.assertEqual(
            matching_note_keys((legacy_base,), (canonical_base,)),
            (legacy_base,),
        )
        self.assertEqual(
            strict_sibling_keys((legacy_sibling,), canonical_base),
            (legacy_sibling,),
        )

    def test_character_pos_is_not_split_even_with_multiple_definitions(self) -> None:
        current_key = NOTE_KEY_SEPARATOR.join(["\u5b57", "", "character", "zi"])
        candidates = build_sense_card_candidates(
            current_note_key=current_key,
            traditional="\u5b57",
            simplified="",
            pos_key="Character",
            pinyin="zi",
            definitions=["letter; character", "style of handwriting", "a surname"],
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].note_key, current_key)
        self.assertEqual(candidates[0].definition, "letter; character | style of handwriting | a surname")
        self.assertEqual(candidates[0].split_disabled_reason, "sense splitting disabled for Character POS")
        self.assertIn(SENSE_SPLIT_SKIPPED_POS_TAG, candidates[0].preview_tags)
        self.assertNotIn(SENSE_SPLIT_WILL_SPLIT_TAG, candidates[0].preview_tags)

    def test_choose_examples_for_senses_balances_displayed_candidates_by_corpus(self) -> None:
        senses = split_definition_senses(["to carry out"])
        candidates = [
            SenseExampleCandidate(zh="z", source="zhwiki", score=100, corpus_group="zhwiki", rank_score=100),
            SenseExampleCandidate(zh="g", source="UNPC", score=80, corpus_group="general", rank_score=80),
            SenseExampleCandidate(zh="l", source="BWB", score=90, corpus_group="literary", rank_score=90),
            SenseExampleCandidate(zh="g2", source="UNPC", score=79, corpus_group="general", rank_score=79),
        ]

        choices = choose_examples_for_senses(
            senses,
            candidates,
            show_candidates=4,
            candidate_group_order=("general", "literary", "zhwiki"),
            prefer_candidate_group_order=True,
        )

        self.assertEqual(choices[0].chosen.zh, "g")
        self.assertEqual([candidate.corpus_group for candidate in choices[0].candidates], [
            "general",
            "literary",
            "zhwiki",
            "general",
        ])

    def test_choose_examples_for_senses_prefers_distinct_close_candidate(self) -> None:
        senses = split_definition_senses(["effective; competent", "of help; useful"])
        examples = [
            FakeScoredExample("\u5f97\u529bA", "The assistant was effective and competent.", "test", 90.0),
            FakeScoredExample("\u5f97\u529bB", "This tool is useful and of great help.", "test", 87.0),
        ]

        chosen = choose_examples_for_senses(senses, examples)

        self.assertEqual([item.chosen.zh for item in chosen if item.chosen], ["\u5f97\u529bA", "\u5f97\u529bB"])
        self.assertFalse(chosen[1].reused)

    def test_choose_examples_for_senses_reuses_when_alternative_is_too_weak(self) -> None:
        senses = split_definition_senses(["effective; competent", "of help; useful"])
        examples = [
            FakeScoredExample("\u5f97\u529bA", "The assistant was effective and useful.", "test", 90.0),
            FakeScoredExample("\u5f97\u529bB", "A poor unrelated sentence.", "test", 40.0),
        ]

        chosen = choose_examples_for_senses(senses, examples)

        self.assertEqual(chosen[0].chosen.zh, "\u5f97\u529bA")
        self.assertEqual(chosen[1].chosen.zh, "\u5f97\u529bA")
        self.assertTrue(chosen[1].reused)

    def test_choose_examples_for_senses_can_require_affinity_for_multi_sense_examples(self) -> None:
        senses = split_definition_senses(["lane", "a surname"])
        examples = [
            FakeScoredExample("A", "There was a fire in her heart.", "test", 95.0),
        ]

        chosen = choose_examples_for_senses(senses, examples, require_affinity_for_multi_sense=True)

        self.assertIsNone(chosen[0].chosen)
        self.assertIsNone(chosen[1].chosen)
        self.assertIn("no scored examples matched", chosen[0].reason)

    def test_definition_affinity_ignores_out_as_standalone_overlap(self) -> None:
        affinity, reason = definition_affinity(
            "to carry out; to conduct",
            "The lips of the two people moved but no sound came out.",
        )

        self.assertEqual(affinity, 0.0)
        self.assertEqual(reason, "no definition/example keyword overlap")

    def test_definition_affinity_stems_direct_verb_matches(self) -> None:
        affinity, reason = definition_affinity(
            "to carry out; to conduct",
            "They were conducting a final soundless negotiation.",
        )

        self.assertGreater(affinity, 0.0)
        self.assertIn("conduct", reason)

    def test_definition_affinity_does_not_strip_eed_words(self) -> None:
        affinity, reason = definition_affinity(
            "to proceed with",
            "The auction could proceed smoothly.",
        )

        self.assertGreater(affinity, 0.0)
        self.assertIn("proceed", reason)

    def test_definition_affinity_ignores_scope_label_words(self) -> None:
        affinity, reason = definition_affinity(
            "government ; (Hong Kong, law, historical) Crown",
            "The Welsh Government gave Welsh official status in law.",
        )

        self.assertEqual(affinity, 3.0)
        self.assertIn("government", reason)
        self.assertNotIn("law", reason)
        self.assertNotIn("historical", reason)

    def test_definition_affinity_preserves_semantic_parentheticals(self) -> None:
        affinity, reason = definition_affinity(
            "(of a blade) sharp; keen",
            "The blade was sharp.",
        )

        self.assertGreaterEqual(affinity, 6.0)
        self.assertIn("blade", reason)
        self.assertIn("sharp", reason)

    def test_definition_affinity_ignores_generic_function_words(self) -> None:
        affinity, reason = definition_affinity(
            "profit (excess of revenue over cost)",
            "The bridge over the river was old.",
        )

        self.assertEqual(affinity, 0.0)
        self.assertEqual(reason, "no definition/example keyword overlap")

    def test_choose_examples_for_senses_blocks_in_advance_false_overlap_when_affinity_is_required(self) -> None:
        senses = split_definition_senses(
            [
                "to proceed with; to carry out; to conduct; to be in progress",
                "to advance; to march",
            ]
        )
        examples = [
            FakeScoredExample(
                "A",
                "The assembly should select two years in advance themes for high-level discussion.",
                "test",
                100.0,
            )
        ]

        chosen = choose_examples_for_senses(senses, examples, require_affinity_for_multi_sense=True)

        self.assertIsNone(chosen[1].chosen)
        self.assertIn("no scored examples matched", chosen[1].reason)

    def test_evaluate_sense_decisions_keeps_matched_sense(self) -> None:
        senses = split_definition_senses(["capable; competent"])
        chosen = choose_examples_for_senses(
            senses,
            [FakeScoredExample("A", "The assistant was competent.", "test", 90.0)],
        )

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[0].decision, "keep")
        self.assertEqual(decisions[0].reasons, ("matched scored corpus example",))

    def test_evaluate_sense_decisions_reviews_unmatched_sense(self) -> None:
        senses = split_definition_senses(["capable; competent", "strong; powerful"])
        chosen = choose_examples_for_senses(senses, [])

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual([item.decision for item in decisions], ["review", "review"])
        self.assertIn("no scored examples available", decisions[0].reasons)

    def test_evaluate_sense_decisions_drops_explicit_low_value_senses(self) -> None:
        senses = split_definition_senses(
            [
                "(obsolete on its own in Standard Chinese) a shield",
                "Used in transcription.",
                "a surname",
                "(Xiang) Particle indicating adverbial use.",
            ]
        )
        chosen = choose_examples_for_senses(senses, [])

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual([item.decision for item in decisions], ["drop", "drop", "drop", "drop"])
        self.assertIn("low-value label: obsolete", decisions[0].reasons)
        self.assertIn("transcription-only sense", decisions[1].reasons)
        self.assertIn("surname-only sense", decisions[2].reasons)
        self.assertIn("low-value label: Xiang", decisions[3].reasons)

    def test_evaluate_sense_decisions_does_not_drop_historical_plain_prose(self) -> None:
        senses = split_definition_senses(
            ["neighbourhood; the size varies according to different historical sources"]
        )
        chosen = choose_examples_for_senses(senses, [])

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[0].decision, "review")

    def test_evaluate_sense_decisions_does_not_auto_drop_historical_label(self) -> None:
        senses = split_definition_senses(["(historical) big-character poster"])
        chosen = choose_examples_for_senses(senses, [])

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[0].decision, "review")

    def test_evaluate_sense_decisions_reports_nearby_pos_evidence(self) -> None:
        senses = split_definition_senses(["to deal with concrete matters"])
        chosen = choose_examples_for_senses(senses, [])
        evidence = NearbyPosEvidence(
            raw_scored_candidates=20,
            rejected_pos_tags={"VA": 13, "JJ": 2},
            related_pos_labels=("Adj",),
        )

        decisions = evaluate_sense_decisions(senses, chosen, nearby_pos_evidence=evidence)

        self.assertEqual(decisions[0].decision, "review")
        self.assertIn("20 scored corpus candidates rejected by POS filter", decisions[0].reasons[0])
        self.assertIn("related POS evidence: Adj", decisions[0].reasons[0])

    def test_evaluate_sense_decisions_reviews_weak_multi_sense_keyword_match(self) -> None:
        senses = split_definition_senses(["capable; competent", "strong; powerful"])
        chosen = choose_examples_for_senses(
            senses,
            [
                FakeScoredExample("A", "The national institution was strong.", "test", 90.0),
            ],
        )

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[1].decision, "review")
        self.assertIn("weak sense evidence", decisions[1].reasons[0])

    def test_evaluate_sense_decisions_reviews_scope_label_only_match(self) -> None:
        senses = split_definition_senses(
            [
                "government",
                "government ; (Hong Kong, law, historical) Crown",
            ]
        )
        chosen = choose_examples_for_senses(
            senses,
            [
                FakeScoredExample(
                    "A",
                    "The Welsh Government gave Welsh official status in law.",
                    "test",
                    90.0,
                ),
            ],
        )

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[1].decision, "review")
        self.assertIn("weak sense evidence", decisions[1].reasons[0])

    def test_evaluate_sense_decisions_keeps_stronger_multi_sense_keyword_match(self) -> None:
        senses = split_definition_senses(["capable; competent", "strong; powerful"])
        chosen = choose_examples_for_senses(
            senses,
            [
                FakeScoredExample("A", "The machine was strong and powerful.", "test", 90.0),
            ],
        )

        decisions = evaluate_sense_decisions(senses, chosen)

        self.assertEqual(decisions[1].decision, "keep")

    def test_evaluate_sense_decisions_drop_beats_nearby_pos_evidence(self) -> None:
        senses = split_definition_senses(["a surname"])
        chosen = choose_examples_for_senses(senses, [])
        evidence = NearbyPosEvidence(
            raw_scored_candidates=15,
            rejected_pos_tags={"CD": 15},
            related_pos_labels=("Det",),
        )

        decisions = evaluate_sense_decisions(senses, chosen, nearby_pos_evidence=evidence)

        self.assertEqual(decisions[0].decision, "drop")
        self.assertEqual(decisions[0].reasons, ("surname-only sense",))


if __name__ == "__main__":
    unittest.main()
