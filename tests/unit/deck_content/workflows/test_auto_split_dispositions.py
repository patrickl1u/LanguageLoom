"""Tests for immutable Auto-Split disposition transitions."""

from __future__ import annotations

from dataclasses import replace
import unittest

from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    selection_with_auto_split_review_candidate,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)
from tests.helpers.selective_add_views import selective_preview


class AutoSplitDispositionTransitionTests(unittest.TestCase):
    def test_review_candidate_cannot_reuse_an_active_sibling_sentence(self) -> None:
        preview = selective_preview()
        sibling = replace(
            preview.options[0],
            option_id="sibling",
            sense_index=2,
        )
        preview = replace(preview, options=(preview.options[0], sibling))
        active_example = _example("active", " Shared sentence. ")
        duplicate = AutoSplitReviewCandidateOption(
            option_id=sibling.option_id,
            example=_example("duplicate", "shared sentence."),
            reason_code=AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
        )
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=(preview.options[0].option_id,),
            example_groups=(
                (preview.options[0].option_id, (active_example,)),
            ),
            chosen_examples=(
                (preview.options[0].option_id, active_example),
            ),
            pronunciation_selections=(
                (
                    preview.options[0].option_id,
                    preview.options[0].pronunciation,
                ),
            ),
        )

        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            selection_with_auto_split_review_candidate(
                selection,
                duplicate,
                (duplicate,),
            )


def _example(option_id: str, text: str) -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        option_id=option_id,
        text=text,
        translation="",
        source_label="UNPC",
        source_filter="auto-split",
        example_source="corpus",
        example_flag="UNPC",
    )


if __name__ == "__main__":
    unittest.main()
