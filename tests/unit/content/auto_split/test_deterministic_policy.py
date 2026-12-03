from __future__ import annotations

import unittest

from anki_builder_app.content.auto_split.deterministic_policy import (
    FrozenAutoSplitDeterministicPolicy,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitLinguisticAnalysis,
    AutoSplitLinguisticToken,
    AutoSplitReasonCode,
    AutoSplitSenseInput,
)


class AutoSplitDeterministicPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = FrozenAutoSplitDeterministicPolicy()
        self.sense = AutoSplitSenseInput("sense", "noun", "dictionary")
        self.candidate = AutoSplitCorpusCandidate(
            sentence="他買了一本詞典。",
            translation="He bought a dictionary.",
            source_id="general",
            source_label="General",
            source_ref="ref",
            example_source="corpus",
            example_flag="General",
            matched_target="詞典",
        )

    def test_exact_target_token_and_pos_pass(self) -> None:
        decision = self.policy.screen(
            sense=self.sense,
            candidate=self.candidate,
            analysis=AutoSplitLinguisticAnalysis(
                analyzer_identity="hanlp",
                tokens=(AutoSplitLinguisticToken("詞典", "NN", 5, 7),),
            ),
        )

        self.assertTrue(decision.accepted)
        self.assertEqual(
            decision.gate_codes,
            (
                AutoSplitGateCode.TARGET_BOUNDARY_PASSED,
                AutoSplitGateCode.PART_OF_SPEECH_CONSENSUS_PASSED,
            ),
        )

    def test_boundary_and_pos_failures_remain_distinct(self) -> None:
        missing = self.policy.screen(
            sense=self.sense,
            candidate=self.candidate,
            analysis=AutoSplitLinguisticAnalysis("hanlp", ()),
        )
        wrong_pos = self.policy.screen(
            sense=self.sense,
            candidate=self.candidate,
            analysis=AutoSplitLinguisticAnalysis(
                "hanlp", (AutoSplitLinguisticToken("詞典", "VV", 5, 7),)
            ),
        )

        self.assertIs(missing.reason_code, AutoSplitReasonCode.BOUNDARY_REJECTED)
        self.assertIs(wrong_pos.reason_code, AutoSplitReasonCode.POS_REJECTED)


if __name__ == "__main__":
    unittest.main()
