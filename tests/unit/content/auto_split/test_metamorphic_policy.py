from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.content.auto_split.metamorphic_policy import (
    evaluate_metamorphic_consistency,
    evaluate_target_absent_decision,
    target_absent_case,
    target_absent_check,
    transformed_review_cases,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
    AutoSplitSenseInput,
)


def _case() -> AutoSplitReviewCase:
    senses = (
        AutoSplitSenseInput("one", "noun", "first", preview_order=0),
        AutoSplitSenseInput("two", "verb", "second", preview_order=1),
    )
    return AutoSplitReviewCase(
        case_id="case",
        term="詞",
        selected_sense_id="one",
        senses=senses,
        candidate=AutoSplitCorpusCandidate(
            sentence="這個詞很常見。",
            translation="This word is common.",
            source_id="general",
            source_label="General",
            source_ref="ref",
            example_source="corpus",
            example_flag="General",
            matched_target="詞",
        ),
        candidate_rank=0,
    )


def _decision() -> AutoSplitReviewerDecision:
    return AutoSplitReviewerDecision(
        True, "one", True, True, True, True, True, True, True
    )


class AutoSplitMetamorphicPolicyTests(unittest.TestCase):
    def test_transformations_are_deterministic_and_target_absent_is_real(self) -> None:
        first = transformed_review_cases(_case(), seed=763)
        second = transformed_review_cases(_case(), seed=763)

        self.assertEqual(first, second)
        self.assertEqual(len(first), 4)
        self.assertTrue(target_absent_check(_case()))

        original = replace(
            _case(),
            candidate=replace(
                _case().candidate,
                sentence="\u8a5e\u8a9e\u548c\u8a5e\u5f59\u90fd\u662f\u8a5e\u3002",
                matched_target="\u8a5e\u8a9e",
                lookup_term="\u8a5e\u5f59",
            ),
        )
        absent = target_absent_case(original)
        self.assertEqual(absent.term, original.term)
        self.assertEqual(
            absent.candidate.matched_target,
            original.candidate.matched_target,
        )
        self.assertEqual(absent.candidate.lookup_term, original.candidate.lookup_term)
        self.assertEqual(
            absent.candidate.translation,
            original.candidate.translation,
        )
        self.assertTrue(target_absent_check(original))
        for surface in (
            original.term,
            original.candidate.matched_target,
            original.candidate.lookup_term,
        ):
            self.assertNotIn(surface, absent.candidate.sentence)

    def test_all_invariant_decisions_must_match(self) -> None:
        decision = _decision()
        gates, reason = evaluate_metamorphic_consistency(decision, (decision,) * 4)
        self.assertEqual(gates, (AutoSplitGateCode.METAMORPHIC_POLICY_PASSED,))
        self.assertIsNone(reason)

        changed = replace(decision, learner_useful=False)
        gates, reason = evaluate_metamorphic_consistency(decision, (decision, decision, changed, decision))
        self.assertEqual(gates, ())
        self.assertIs(reason, AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO)

    def test_target_absent_requires_the_exact_negative_control_signature(
        self,
    ) -> None:
        absent = replace(
            _decision(),
            accepted=False,
            independent_lexeme=False,
        )
        self.assertEqual(
            evaluate_target_absent_decision(absent, expected_sense_id="one"),
            ((AutoSplitGateCode.TARGET_ABSENT_CHECK_PASSED,), None),
        )

        for field in (
            "accepted",
            "independent_lexeme",
        ):
            with self.subTest(field=field):
                self.assertEqual(
                    evaluate_target_absent_decision(
                        replace(absent, **{field: True}),
                        expected_sense_id="one",
                    ),
                    ((), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO),
                )

        self.assertEqual(
            evaluate_target_absent_decision(absent, expected_sense_id="two"),
            ((), AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE),
        )


if __name__ == "__main__":
    unittest.main()
