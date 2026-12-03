from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from anki_builder_app.content.auto_split.models import (
    AutoSplitProposalStatus,
    AutoSplitQualificationSemanticFailureCount,
    AutoSplitQualificationSemanticOperation,
    AutoSplitQualificationSemanticPredicate,
    AutoSplitQualificationStage,
    AutoSplitQualificationStageTrace,
    AutoSplitReasonCode,
    AutoSplitSenseInput,
)


class AutoSplitModelTests(unittest.TestCase):
    def test_values_are_immutable_and_reasons_are_closed(self) -> None:
        value = AutoSplitSenseInput("sense-v1-" + "0" * 64, "noun", "meaning")

        with self.assertRaises(FrozenInstanceError):
            value.definition = "changed"  # type: ignore[misc]
        self.assertEqual(tuple(AutoSplitProposalStatus), ("ready", "abstained", "failed"))

    def test_qualification_stage_values_and_aggregate_shape_are_closed(
        self,
    ) -> None:
        self.assertEqual(
            tuple(AutoSplitQualificationStage),
            (
                "candidate_screen",
                "reviewer_b",
                "first_critic",
                "reviewer_a",
                "metamorphic",
                "target_absent",
                "consensus",
                "proposal",
            ),
        )
        trace = AutoSplitQualificationStageTrace(
            AutoSplitQualificationStage.REVIEWER_B,
            3,
            1,
            2,
            ((AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO, 2),),
            (
                AutoSplitQualificationSemanticFailureCount(
                    AutoSplitQualificationSemanticOperation.REVIEWER_B,
                    AutoSplitQualificationSemanticPredicate.ACCEPTED,
                    2,
                ),
            ),
        )

        self.assertEqual(trace.entered_count, 3)
        self.assertEqual(
            tuple(AutoSplitQualificationSemanticOperation),
            (
                "reviewer_b",
                "first_critic",
                "reviewer_a",
                "metamorphic_exact_repeat",
                "metamorphic_sense_index_permuted",
                "metamorphic_sense_order_reversed",
                "metamorphic_unrelated_distractor",
                "target_absent",
                "consensus",
            ),
        )
        with self.assertRaisesRegex(ValueError, "must be integers"):
            AutoSplitQualificationStageTrace(
                AutoSplitQualificationStage.PROPOSAL,
                True,
                1,
                0,
            )
        with self.assertRaisesRegex(ValueError, "unique and sorted"):
            AutoSplitQualificationStageTrace(
                AutoSplitQualificationStage.PROPOSAL,
                2,
                0,
                2,
                (
                    (AutoSplitReasonCode.NOT_ALLOWED, 1),
                    (AutoSplitReasonCode.INVALID_REQUEST, 1),
                ),
            )
        with self.assertRaisesRegex(ValueError, "classify every rejection"):
            AutoSplitQualificationStageTrace(
                AutoSplitQualificationStage.PROPOSAL,
                2,
                0,
                2,
                ((AutoSplitReasonCode.NOT_ALLOWED, 1),),
            )
        with self.assertRaisesRegex(ValueError, "incompatible"):
            AutoSplitQualificationSemanticFailureCount(
                AutoSplitQualificationSemanticOperation.FIRST_CRITIC,
                AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
                1,
            )
        with self.assertRaisesRegex(ValueError, "requires aggregate failures"):
            AutoSplitQualificationStageTrace(
                AutoSplitQualificationStage.REVIEWER_A,
                2,
                1,
                1,
                ((AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO, 1),),
            )


if __name__ == "__main__":
    unittest.main()
