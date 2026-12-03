from __future__ import annotations

import unittest
from dataclasses import replace

from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitReasonCode,
)
from anki_builder_app.content.auto_split.sentence_quality import (
    evaluate_sentence_quality,
    safe_display_translation,
)


def _candidate() -> AutoSplitCorpusCandidate:
    return AutoSplitCorpusCandidate(
        sentence="他買了2本詞典。",
        translation="He bought 2 dictionaries.",
        source_id="general",
        source_label="General",
        source_ref="ref",
        example_source="corpus",
        example_flag="General",
        matched_target="詞典",
    )


class AutoSplitSentenceQualityTests(unittest.TestCase):
    def test_complete_targeted_sentence_passes_the_local_gate(self) -> None:
        decision = evaluate_sentence_quality(_candidate())

        self.assertTrue(decision.accepted)
        self.assertEqual(
            decision.gate_codes,
            (AutoSplitGateCode.SENTENCE_COMPLETE,),
        )

    def test_translation_is_optional_and_cannot_reject_matching(self) -> None:
        for translation in ("", "He bought 3 dictionaries.", "bad\x00data"):
            with self.subTest(translation=translation):
                self.assertTrue(
                    evaluate_sentence_quality(
                        replace(_candidate(), translation=translation)
                    ).accepted
                )

        rejected = evaluate_sentence_quality(
            replace(_candidate(), matched_target="缺少")
        )
        self.assertFalse(rejected.accepted)
        self.assertIs(
            rejected.reason_code,
            AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED,
        )

    def test_length_bounds_count_compact_json_escaping(self) -> None:
        target = '"' * 64
        candidate = replace(
            _candidate(),
            sentence=target + "\u53e5" * 371 + "\u3002",
            matched_target=target,
        )

        self.assertTrue(evaluate_sentence_quality(candidate).accepted)
        self.assertEqual(safe_display_translation('  translation  '), "translation")
        self.assertEqual(safe_display_translation('"' * 501), "")
        self.assertEqual(safe_display_translation(" " * 1_001 + "translation"), "")
        self.assertEqual(safe_display_translation("bad\x00data"), "")


if __name__ == "__main__":
    unittest.main()
