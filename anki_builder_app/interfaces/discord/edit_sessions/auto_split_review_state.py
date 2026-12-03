"""Pure state transitions shared by Add and Rebuild Auto-Split reviews."""

from __future__ import annotations

from dataclasses import replace

from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
    require_unique_auto_split_examples,
    selection_with_auto_split_review_candidate,
    selection_without_auto_split_review_candidate,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    selection_with_auto_split_example,
    selection_with_auto_split_example_candidates,
    selection_with_custom_auto_split_example,
)

from .models import DiscordAutoSplitReview


def apply_abstention_disposition(
    selection: SelectiveSenseSelection,
    review: DiscordAutoSplitReview,
    *,
    revision: int,
    option_id: str,
    disposition: AutoSplitSenseDisposition,
    clear_preserved_option: bool,
) -> tuple[SelectiveSenseSelection, DiscordAutoSplitReview]:
    """Suspend or omit one non-required sense and remove its selected example."""

    if disposition not in {
        AutoSplitSenseDisposition.SUSPEND,
        AutoSplitSenseDisposition.OMIT,
    }:
        raise ValueError("only unmatched Auto-Split senses may change disposition")
    found = False
    updated = []
    for entry in review.dispositions:
        if entry.option_id != option_id:
            updated.append(entry)
            continue
        if (
            entry.disposition is AutoSplitSenseDisposition.ACTIVE
            and option_id in review.recommended_option_ids
            and option_id not in review.manually_overridden_option_ids
        ):
            raise ValueError("recommended Auto-Split senses remain active")
        found = True
        updated.append(
            replace(
                entry,
                disposition=disposition,
                reason_code=(
                    entry.reason_code
                    or AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED
                ),
            )
        )
    if not found:
        raise ValueError("Auto-Split disposition option is unknown")
    if option_id in selection.selected_option_ids:
        selection = selection_without_auto_split_review_candidate(selection, option_id)
    return selection, replace(
        review,
        revision=revision,
        dispositions=tuple(updated),
        manually_overridden_option_ids=tuple(
            selected_id
            for selected_id in review.manually_overridden_option_ids
            if selected_id != option_id
        ),
        preserve_option_id=(
            ""
            if clear_preserved_option
            and disposition is AutoSplitSenseDisposition.OMIT
            and review.preserve_option_id == option_id
            else review.preserve_option_id
        ),
    )


def publish_example_candidates(
    selection: SelectiveSenseSelection,
    review: DiscordAutoSplitReview,
    *,
    revision: int,
    option_id: str,
    candidates: tuple[SelectiveExampleCandidate, ...],
) -> tuple[SelectiveSenseSelection, DiscordAutoSplitReview]:
    """Publish revision-bound replacement candidates for one active sense."""

    return (
        selection_with_auto_split_example_candidates(
            selection,
            option_id=option_id,
            candidates=candidates,
        ),
        replace(review, revision=revision),
    )


def select_example(
    selection: SelectiveSenseSelection,
    review: DiscordAutoSplitReview,
    *,
    revision: int,
    option_id: str,
    example_id: str,
) -> tuple[SelectiveSenseSelection, DiscordAutoSplitReview]:
    """Select one published candidate and retain provenance state."""

    return (
        selection_with_auto_split_example(
            selection,
            option_id=option_id,
            example_id=example_id,
        ),
        review.with_example_selection(
            revision=revision,
            option_id=option_id,
            example_id=example_id,
        ),
    )


def select_custom_example(
    selection: SelectiveSenseSelection,
    review: DiscordAutoSplitReview,
    *,
    revision: int,
    option_id: str,
    sentence: str,
    source: str,
) -> tuple[SelectiveSenseSelection, DiscordAutoSplitReview]:
    """Select a custom replacement while leaving sibling senses unchanged."""

    updated_selection = selection_with_custom_auto_split_example(
        selection,
        option_id=option_id,
        sentence=sentence,
        source=source,
    )
    return (
        updated_selection,
        review.with_example_selection(
            revision=revision,
            option_id=option_id,
            example_id=updated_selection.selected_examples[option_id].option_id,
        ),
    )


def select_review_candidate(
    selection: SelectiveSenseSelection,
    review: DiscordAutoSplitReview,
    *,
    revision: int,
    option_id: str,
    example_id: str,
) -> tuple[SelectiveSenseSelection, DiscordAutoSplitReview]:
    """Activate one explicit human-reviewed fallback candidate."""

    if option_id in review.recommended_option_ids:
        raise ValueError("recommended Auto-Split senses have no fallback choice")
    selected = next(
        (
            candidate
            for candidate in review.review_candidates
            if candidate.option_id == option_id
            and candidate.example.option_id == example_id
        ),
        None,
    )
    if selected is None:
        raise ValueError("Auto-Split review candidate is unknown")
    return (
        selection_with_auto_split_review_candidate(
            selection,
            selected,
            review.review_candidates,
        ),
        replace(
            review,
            revision=revision,
            dispositions=tuple(
                replace(
                    entry,
                    disposition=AutoSplitSenseDisposition.ACTIVE,
                    reason_code=None,
                )
                if entry.option_id == option_id
                else entry
                for entry in review.dispositions
            ),
        ),
    )


def claim_confirmation(review: DiscordAutoSplitReview) -> DiscordAutoSplitReview:
    """Mark a complete review as saving without owning the session transaction."""

    if review.saving:
        raise ValueError("Auto-Split confirmation is already saving")
    if any(
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        for entry in review.dispositions
    ):
        raise ValueError("unresolved Auto-Split senses cannot be confirmed")
    return replace(review, saving=True)


def require_active_example_sense(
    review: DiscordAutoSplitReview,
    option_id: str,
) -> None:
    entry = next(
        (value for value in review.dispositions if value.option_id == option_id),
        None,
    )
    if entry is None or entry.disposition is not AutoSplitSenseDisposition.ACTIVE:
        raise ValueError("Auto-Split example changes require an active sense")


def validate_auto_split_selection(
    selection: SelectiveSenseSelection,
    provenance: AutoSplitReviewProvenance,
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
) -> None:
    active_ids = {
        entry.option_id
        for entry in dispositions
        if entry.disposition is AutoSplitSenseDisposition.ACTIVE
    }
    if active_ids != set(selection.selected_option_ids):
        raise ValueError(
            "active Auto-Split dispositions must match the reviewed selection"
        )
    if active_ids != set(selection.selected_examples):
        raise ValueError(
            "every active Auto-Split sense requires one reviewed example"
        )
    require_unique_auto_split_examples(selection.selected_examples)
    if provenance.suggestion_count != len(active_ids):
        raise ValueError("Auto-Split suggestion count does not match dispositions")
    if provenance.abstention_count != len(dispositions) - len(active_ids):
        raise ValueError("Auto-Split abstention count does not match dispositions")
