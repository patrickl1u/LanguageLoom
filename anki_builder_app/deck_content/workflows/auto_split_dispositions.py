"""Immutable user-reviewed dispositions for one Auto-Split sense family."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from anki_builder_app.content.auto_split.identity import normalize_sentence
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    validated_option_pronunciation,
)


class AutoSplitSenseDisposition(StrEnum):
    """Explicit outcome chosen for one visible sense before persistence."""

    ACTIVE = "active"
    NEEDS_REVIEW = "needs_review"
    SUSPEND = "suspend"
    OMIT = "omit"


@dataclass(frozen=True, slots=True)
class AutoSplitSenseDispositionEntry:
    """Server-owned disposition and optional content-level abstention reason."""

    option_id: str
    disposition: AutoSplitSenseDisposition
    reason_code: AutoSplitReasonCode | None = None

    def __post_init__(self) -> None:
        if not self.option_id.strip():
            raise ValueError("Auto-Split disposition option id must not be blank")
        if not isinstance(self.disposition, AutoSplitSenseDisposition):
            raise ValueError("Auto-Split sense disposition is not closed")
        if self.disposition is AutoSplitSenseDisposition.ACTIVE:
            if self.reason_code is not None:
                raise ValueError("active Auto-Split senses cannot retain an abstention")
            return
        if not isinstance(self.reason_code, AutoSplitReasonCode):
            raise ValueError(
                "suspended or omitted Auto-Split senses require a closed reason"
            )


@dataclass(frozen=True, slots=True)
class AutoSplitReviewCandidateOption:
    """One unconfirmed corpus example exposed for an explicit human choice."""

    option_id: str
    example: SelectiveExampleCandidate
    reason_code: AutoSplitReasonCode


def validate_auto_split_dispositions(
    entries: tuple[AutoSplitSenseDispositionEntry, ...],
    *,
    expected_option_ids: tuple[str, ...],
) -> tuple[AutoSplitSenseDispositionEntry, ...]:
    """Require one exact, unique disposition for every immutable preview option."""

    option_ids = tuple(entry.option_id for entry in entries)
    if len(option_ids) != len(set(option_ids)):
        raise ValueError("Auto-Split dispositions contain duplicate option ids")
    if set(option_ids) != set(expected_option_ids):
        raise ValueError("Auto-Split dispositions must account for every preview option")
    if len(option_ids) != len(expected_option_ids):
        raise ValueError("Auto-Split dispositions must be unique and complete")
    return entries


def require_resolved_auto_split_dispositions(
    entries: tuple[AutoSplitSenseDispositionEntry, ...],
) -> tuple[AutoSplitSenseDispositionEntry, ...]:
    """Reject any family that has not received an explicit human disposition."""

    if any(
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        for entry in entries
    ):
        raise ValueError("unresolved Auto-Split senses cannot be persisted")
    return entries


def require_unique_auto_split_examples(
    examples: Mapping[str, SelectiveExampleCandidate],
) -> Mapping[str, SelectiveExampleCandidate]:
    """Prevent human fallbacks from reusing one sentence across sibling senses."""

    sentence_keys = tuple(
        normalize_sentence(candidate.text) for candidate in examples.values()
    )
    if len(sentence_keys) != len(set(sentence_keys)):
        raise ValueError("Auto-Split active senses cannot reuse a sibling sentence")
    return examples


def validate_auto_split_review_candidates(
    candidates: tuple[AutoSplitReviewCandidateOption, ...],
    *,
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
) -> tuple[AutoSplitReviewCandidateOption, ...]:
    """Require unique candidates owned by initially unmatched senses."""

    disposition_by_id = {entry.option_id: entry for entry in dispositions}
    candidate_ids = [candidate.example.option_id for candidate in candidates]
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("Auto-Split review candidate ids must be unique")
    for candidate in candidates:
        entry = disposition_by_id.get(candidate.option_id)
        if entry is None:
            raise ValueError("Auto-Split review candidate sense is unknown")
        if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
            raise ValueError("recommended senses cannot retain review candidates")
        if candidate.reason_code not in {
            AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
            AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
            AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
        }:
            raise ValueError("Auto-Split review candidate reason is not reviewable")
    return candidates


def selection_with_auto_split_review_candidate(
    selection: SelectiveSenseSelection,
    selected: AutoSplitReviewCandidateOption,
    available: tuple[AutoSplitReviewCandidateOption, ...],
) -> SelectiveSenseSelection:
    """Activate one explicit human-selected fallback example."""

    matching = tuple(
        candidate for candidate in available if candidate.option_id == selected.option_id
    )
    if selected not in matching:
        raise ValueError("Auto-Split review candidate is not available for this sense")
    selected_ids = set(selection.selected_option_ids)
    selected_ids.add(selected.option_id)
    ordered_ids = tuple(
        option.option_id
        for option in selection.preview.options
        if option.option_id in selected_ids
    )
    groups = selection.examples_by_option
    groups[selected.option_id] = tuple(candidate.example for candidate in matching)
    chosen = selection.selected_examples
    chosen[selected.option_id] = selected.example
    require_unique_auto_split_examples(chosen)
    pronunciations = selection.pronunciation_selection_map
    pronunciations[selected.option_id] = validated_option_pronunciation(
        selection.preview.option_by_id(selected.option_id),
        pronunciations.get(selected.option_id),
    )
    return replace(
        selection,
        selected_option_ids=ordered_ids,
        example_groups=tuple(groups.items()),
        chosen_examples=tuple(chosen.items()),
        pronunciation_selections=tuple(pronunciations.items()),
    )


def selection_without_auto_split_review_candidate(
    selection: SelectiveSenseSelection,
    option_id: str,
) -> SelectiveSenseSelection:
    """Return a user-activated fallback sense to suspended or omitted state."""

    selected_ids = tuple(
        selected_id
        for selected_id in selection.selected_option_ids
        if selected_id != option_id
    )
    groups = selection.examples_by_option
    groups.pop(option_id, None)
    chosen = selection.selected_examples
    chosen.pop(option_id, None)
    pronunciations = selection.pronunciation_selection_map
    pronunciations.pop(option_id, None)
    return replace(
        selection,
        selected_option_ids=selected_ids,
        example_groups=tuple(groups.items()),
        chosen_examples=tuple(chosen.items()),
        pronunciation_selections=tuple(pronunciations.items()),
    )
