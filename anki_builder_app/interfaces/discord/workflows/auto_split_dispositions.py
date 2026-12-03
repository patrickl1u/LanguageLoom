"""Shared Discord presentation for explicit Auto-Split dispositions."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

import discord

from anki_builder_app.content.auto_split.identity import normalize_sentence
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.content.examples.metadata import EXAMPLE_SOURCE_CORPUS
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    DiscordAutoSplitReview,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    MAX_EMBED_FIELDS,
    MAX_FIELD_VALUE,
    MIN_TRIMMED_FIELD_VALUE,
    TARGET_TOTAL_EMBED_CHARS,
    embed_char_count,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    example_option_description,
    example_option_label,
    truncate,
)


AUTO_SPLIT_REVIEW_COLOR = 0x5865F2
AUTO_SPLIT_CONFIRM_COLOR = 0x57F287
MAX_AUTO_SPLIT_EXAMPLE_OPTIONS = 25


_ABSTENTION_MESSAGES = {
    AutoSplitReasonCode.NO_CORPUS_CANDIDATE: ("No corpus sentence matched this sense."),
    AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED: (
        "Candidate sentences did not meet the example quality rules."
    ),
    AutoSplitReasonCode.BOUNDARY_REJECTED: (
        "Candidate sentences did not use the term at a valid boundary."
    ),
    AutoSplitReasonCode.POS_REJECTED: (
        "Candidate usage did not match this part of speech."
    ),
    AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO: (
        "Semantic review could not confirm this sense."
    ),
    AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO: (
        "Independent quality review could not confirm the example."
    ),
    AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED: (
        "This ranked fallback passed structural checks but was not sent through "
        "automatic semantic review."
    ),
    AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED: (
        "No reviewed candidate could be confirmed for this sense."
    ),
    AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE: (
        "The accepted sentence duplicated another sense in this family."
    ),
}


@dataclass(frozen=True, slots=True)
class AutoSplitDispositionCounts:
    active: int
    needs_review: int
    suspended: int
    omitted: int

    @property
    def retained(self) -> int:
        return self.active + self.suspended

    @property
    def total(self) -> int:
        return self.retained + self.needs_review + self.omitted


def auto_split_disposition_counts(
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
) -> AutoSplitDispositionCounts:
    """Count the closed outcomes in one complete reviewed family."""

    return AutoSplitDispositionCounts(
        active=sum(
            entry.disposition is AutoSplitSenseDisposition.ACTIVE
            for entry in dispositions
        ),
        needs_review=sum(
            entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
            for entry in dispositions
        ),
        suspended=sum(
            entry.disposition is AutoSplitSenseDisposition.SUSPEND
            for entry in dispositions
        ),
        omitted=sum(
            entry.disposition is AutoSplitSenseDisposition.OMIT
            for entry in dispositions
        ),
    )


def auto_split_review_cta_label(counts: AutoSplitDispositionCounts) -> str:
    """Describe the next safe action for one disposition review."""

    if counts.needs_review:
        sense_label = "Sense" if counts.needs_review == 1 else "Senses"
        return f"Resolve {counts.needs_review} {sense_label} First"
    if counts.retained == 0:
        return "Keep a Sense to Continue"
    return "Review cards"


def retained_auto_split_option_ids(
    review: DiscordAutoSplitReview,
) -> tuple[str, ...]:
    """Return active and suspended option ids in immutable preview order."""

    return tuple(
        entry.option_id
        for entry in review.dispositions
        if entry.disposition
        in {AutoSplitSenseDisposition.ACTIVE, AutoSplitSenseDisposition.SUSPEND}
    )


def auto_split_review_candidates(
    review: DiscordAutoSplitReview,
    option_id: str,
) -> tuple[AutoSplitReviewCandidateOption, ...]:
    """Return review candidates for one sense in their stable display order."""

    return tuple(
        candidate
        for candidate in review.review_candidates
        if candidate.option_id == option_id
    )


def available_auto_split_review_candidates(
    review: DiscordAutoSplitReview,
    option_id: str,
    selected_examples: Mapping[str, SelectiveExampleCandidate],
) -> tuple[AutoSplitReviewCandidateOption, ...]:
    """Exclude candidates already active for another sibling sense."""

    used_sentence_keys = {
        normalize_sentence(example.text)
        for selected_option_id, example in selected_examples.items()
        if selected_option_id != option_id
    }
    return tuple(
        candidate
        for candidate in auto_split_review_candidates(review, option_id)
        if normalize_sentence(candidate.example.text) not in used_sentence_keys
    )


def replacement_auto_split_example_candidates(
    candidates: tuple[SelectiveExampleCandidate, ...],
    selected: SelectiveExampleCandidate,
) -> tuple[SelectiveExampleCandidate, ...]:
    """Keep the current choice visible within Discord's select-menu limit."""

    return (
        selected,
        *(
            candidate
            for candidate in candidates
            if candidate.option_id != selected.option_id
        ),
    )[:MAX_AUTO_SPLIT_EXAMPLE_OPTIONS]


class AutoSplitCandidateMenu(discord.ui.Select):
    """Choose and immediately apply one candidate for the visible sense."""

    def __init__(
        self,
        candidates: tuple[AutoSplitReviewCandidateOption, ...],
        *,
        selected_example: SelectiveExampleCandidate | None,
        on_select: Callable[[discord.Interaction, str], Awaitable[None]],
        candidate_numbers: Mapping[str, int] | None = None,
        display: ChineseDisplayFormatter | None = None,
    ) -> None:
        self._on_select = on_select
        display_numbers = candidate_numbers or {}
        options = [
            discord.SelectOption(
                label=truncate(
                    f"{display_numbers.get(candidate.example.option_id, index)}. "
                    f"{candidate.example.text}",
                    100,
                    display=display,
                ),
                value=candidate.example.option_id,
                description=truncate(
                    "Source: "
                    f"{candidate.example.source_label or candidate.example.example_source or candidate.example.source_filter or 'unavailable'}",
                    100,
                    display=display,
                ),
                default=(
                    selected_example is not None
                    and selected_example.option_id == candidate.example.option_id
                ),
            )
            for index, candidate in enumerate(candidates, 1)
        ]
        super().__init__(
            placeholder="Choose a candidate to use...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._on_select(interaction, self.values[0])


class AutoSplitExampleReplacementMenu(discord.ui.Select):
    """Choose a manually reviewed replacement for one active sense."""

    def __init__(
        self,
        candidates: tuple[SelectiveExampleCandidate, ...],
        *,
        selected_example: SelectiveExampleCandidate,
        recommended_example_id: str | None,
        on_select: Callable[[discord.Interaction, str], Awaitable[None]],
        display: ChineseDisplayFormatter | None = None,
    ) -> None:
        _validate_example_replacement_candidates(candidates, selected_example)
        if len(candidates) > MAX_AUTO_SPLIT_EXAMPLE_OPTIONS:
            raise ValueError(
                "Auto-Split example replacements exceed Discord's select limit"
            )
        self._on_select = on_select
        alternatives = tuple(
            candidate
            for candidate in candidates
            if candidate.option_id != selected_example.option_id
        )
        numbered_alternatives = {
            candidate.option_id: index
            for index, candidate in enumerate(alternatives, 1)
        }
        options = []
        for candidate in candidates:
            is_current = candidate.option_id == selected_example.option_id
            is_recommended = candidate.option_id == recommended_example_id
            if is_current:
                origin = "Auto-Split" if is_recommended else "manual"
                label_prefix = f"Current ({origin}) — "
            else:
                origin = "Auto-Split original — " if is_recommended else ""
                label_prefix = f"{numbered_alternatives[candidate.option_id]}. {origin}"
            options.append(
                discord.SelectOption(
                    label=truncate(
                        f"{label_prefix}{example_option_label(candidate, display=display)}",
                        100,
                        display=display,
                    ),
                    value=candidate.option_id,
                    description=example_option_description(candidate, display=display),
                    default=is_current,
                )
            )
        super().__init__(
            placeholder="Choose a replacement example...",
            options=options,
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._on_select(interaction, self.values[0])


def first_unresolved_auto_split_index(
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
) -> int:
    """Open a review at its first unresolved sense, or its first sense."""

    if not dispositions:
        raise ValueError("Auto-Split disposition review cannot be empty")
    return next(
        (
            index
            for index, entry in enumerate(dispositions)
            if entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        ),
        0,
    )


def next_unresolved_auto_split_index(
    dispositions: tuple[AutoSplitSenseDispositionEntry, ...],
    *,
    current_index: int,
) -> int:
    """Advance to the next unresolved sense, wrapping once if necessary."""

    if current_index < 0 or current_index >= len(dispositions):
        raise ValueError("Auto-Split disposition review index is out of range")
    for offset in range(1, len(dispositions) + 1):
        index = (current_index + offset) % len(dispositions)
        if dispositions[index].disposition is AutoSplitSenseDisposition.NEEDS_REVIEW:
            return index
    return current_index


def _review_candidate_metadata(
    candidate: AutoSplitReviewCandidateOption,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Render lower-priority detail that may be shortened after the sentence."""

    source = truncate(_example_source(candidate.example), 100, display=display)
    reason = auto_split_abstention_message(candidate.reason_code)
    translation = candidate.example.translation.strip() or "No translation available."
    provenance = _example_provenance_lines(candidate.example, source=source)
    return "\n".join(
        (
            *provenance,
            f"Review reason: {reason}",
            f"Translation: {translation}",
        )
    )


def _review_candidate_field_value(
    candidate: AutoSplitReviewCandidateOption,
    *,
    metadata_budget: int,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Keep the exact sentence and spend only remaining space on metadata."""

    sentence = display.text(candidate.example.text).strip() if display is not None else candidate.example.text.strip()
    if not sentence:
        raise ValueError("Auto-Split review candidate sentence cannot be empty")
    if len(sentence) > MAX_FIELD_VALUE:
        raise ValueError(
            "Auto-Split review candidate sentence exceeds Discord's field limit"
        )
    available_metadata = min(
        max(0, metadata_budget),
        MAX_FIELD_VALUE - len(sentence) - 1,
    )
    if available_metadata <= 3:
        return sentence
    metadata = truncate(
        _review_candidate_metadata(candidate, display=display),
        available_metadata,
        display=display,
    )
    return f"{sentence}\n{metadata}"


def _candidate_metadata_budgets(
    candidates: tuple[AutoSplitReviewCandidateOption, ...],
    *,
    available_chars: int,
    display: ChineseDisplayFormatter | None = None,
) -> tuple[int, ...]:
    """Share the remaining embed budget without ever shortening a sentence."""

    desired = [
        min(
            len(_review_candidate_metadata(candidate, display=display)),
            MAX_FIELD_VALUE - len(display.text(candidate.example.text).strip() if display is not None else candidate.example.text.strip()) - 1,
        )
        for candidate in candidates
    ]
    allocations = [0] * len(candidates)
    remaining = max(0, available_chars - len(candidates))
    while remaining:
        progressed = False
        for index, desired_budget in enumerate(desired):
            if allocations[index] >= desired_budget:
                continue
            allocations[index] += 1
            remaining -= 1
            progressed = True
            if not remaining:
                break
        if not progressed:
            break
    return tuple(allocations)


def _example_source(candidate: SelectiveExampleCandidate) -> str:
    return (
        candidate.example_flag
        or candidate.source_label
        or candidate.example_source
        or candidate.source_filter
        or "Source unavailable"
    )


def _example_storage_classification(
    candidate: SelectiveExampleCandidate,
) -> str:
    """Return the distinct corpus classification stored in ExampleSource."""

    value = candidate.example_source.strip()
    return value if value.casefold() == EXAMPLE_SOURCE_CORPUS else ""


def _example_provenance_lines(
    candidate: SelectiveExampleCandidate,
    *,
    source: str | None = None,
) -> tuple[str, ...]:
    """Render the human source and distinct Anki storage classification."""

    lines = [f"Source: {source or _example_source(candidate)}"]
    storage_classification = _example_storage_classification(candidate)
    if storage_classification:
        lines.append(f"ExampleSource: {storage_classification}")
    return tuple(lines)


def _replacement_example_field_value(
    candidate: SelectiveExampleCandidate,
    *,
    max_chars: int,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Render one ordinary candidate with all review-critical labels visible."""

    if max_chars < 80:
        raise ValueError("Auto-Split replacement candidate budget is too small")
    sentence = candidate.text.strip()
    if not sentence:
        raise ValueError("Auto-Split replacement candidate sentence cannot be empty")
    translation = candidate.translation.strip() or "No translation available."
    source = _example_source(candidate)
    storage_classification = _example_storage_classification(candidate)
    storage_line = (
        f"\nExampleSource: {storage_classification}" if storage_classification else ""
    )
    label_chars = len("Sentence: \nTranslation: \nSource: ") + len(storage_line)
    value_budget = max_chars - label_chars
    source_budget = min(100, max(12, value_budget // 5))
    translation_budget = min(300, max(18, value_budget // 3))
    sentence_budget = value_budget - source_budget - translation_budget
    if sentence_budget < 18:
        shortfall = 18 - sentence_budget
        translation_reduction = min(
            shortfall,
            max(0, translation_budget - 18),
        )
        translation_budget -= translation_reduction
        shortfall -= translation_reduction
        source_budget -= min(shortfall, max(0, source_budget - 12))
        sentence_budget = value_budget - source_budget - translation_budget
    value = (
        f"Sentence: {truncate(sentence, sentence_budget, display=display)}\n"
        f"Translation: {truncate(translation, translation_budget, display=display)}\n"
        f"Source: {truncate(source, source_budget, display=display)}"
        f"{storage_line}"
    )
    if len(value) > max_chars:
        raise AssertionError("Auto-Split replacement field exceeded its budget")
    return value


def _validate_example_replacement_candidates(
    candidates: tuple[SelectiveExampleCandidate, ...],
    current_example: SelectiveExampleCandidate,
) -> None:
    if not candidates:
        raise ValueError("Auto-Split example replacement requires candidates")
    candidate_ids = tuple(candidate.option_id for candidate in candidates)
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("Auto-Split example replacements contain duplicate ids")
    if any(not candidate.text.strip() for candidate in candidates):
        raise ValueError("Auto-Split replacement candidate sentence cannot be empty")
    if current_example.option_id not in candidate_ids:
        raise ValueError(
            "Auto-Split example replacements must include the current example"
        )
    matching_current = next(
        candidate
        for candidate in candidates
        if candidate.option_id == current_example.option_id
    )
    if matching_current != current_example:
        raise ValueError(
            "Auto-Split replacement current example does not match its candidate"
        )


def auto_split_example_replacement_payload(
    preview: SelectiveAddPreview,
    review: DiscordAutoSplitReview,
    *,
    option_id: str,
    current_example: SelectiveExampleCandidate,
    candidates: tuple[SelectiveExampleCandidate, ...],
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render a bounded human-review picker for one active Auto-Split sense."""

    matching_entries = tuple(
        entry for entry in review.dispositions if entry.option_id == option_id
    )
    if len(matching_entries) != 1:
        raise ValueError("Auto-Split replacement requires one known sense")
    if matching_entries[0].disposition is not AutoSplitSenseDisposition.ACTIVE:
        raise ValueError("Auto-Split replacement requires an active sense")
    _validate_example_replacement_candidates(candidates, current_example)
    alternatives = tuple(
        candidate
        for candidate in candidates
        if candidate.option_id != current_example.option_id
    )
    if len(alternatives) + 2 > MAX_EMBED_FIELDS:
        raise ValueError("Auto-Split example replacements exceed Discord's field limit")

    option = preview.option_by_id(option_id)
    title = truncate(f"Change Example: {preview.term}", 256, display=display)
    fields = [
        DiscordEmbedFieldSpec(
            "Sense",
            truncate(
                f"{option.pos_label or 'Part of speech unavailable'} — "
                f"{option.definition}",
                800,
                display=display,
            ),
        ),
        DiscordEmbedFieldSpec(
            "Current example",
            _replacement_example_field_value(
                current_example, max_chars=800, display=display
            ),
        ),
    ]
    alternative_names = tuple(
        f"Alternative {index}" for index in range(1, len(alternatives) + 1)
    )
    minimum_embed = DiscordEmbedSpec(
        title=title,
        color=AUTO_SPLIT_REVIEW_COLOR,
        fields=(
            *fields,
            *(
                DiscordEmbedFieldSpec(name, "Candidate details")
                for name in alternative_names
            ),
        ),
    )
    remaining_chars = TARGET_TOTAL_EMBED_CHARS - embed_char_count(minimum_embed)
    if alternatives:
        per_candidate_budget = min(
            MAX_FIELD_VALUE,
            len("Candidate details") + remaining_chars // len(alternatives),
        )
        if per_candidate_budget < 80:
            raise ValueError(
                "Auto-Split example replacements exceed Discord's review budget"
            )
        fields.extend(
            DiscordEmbedFieldSpec(
                name,
                _replacement_example_field_value(
                    candidate, max_chars=per_candidate_budget, display=display
                ),
            )
            for name, candidate in zip(
                alternative_names,
                alternatives,
                strict=True,
            )
        )
    embed = DiscordEmbedSpec(
        title=title,
        color=AUTO_SPLIT_REVIEW_COLOR,
        fields=tuple(fields),
    )
    if embed_char_count(embed) > TARGET_TOTAL_EMBED_CHARS:
        raise AssertionError("Auto-Split replacement review exceeded its budget")
    alternative_feedback = (
        "Choose a numbered replacement below, use Custom Example, or keep the "
        "current example."
        if alternatives
        else "No additional example alternatives are available; use Custom "
        "Example or keep the current example."
    )
    return DiscordMessagePayload(
        content=(
            "Any replacement is a manual choice and is not confirmed by Auto-Split. "
            f"{alternative_feedback} Only this sense's example will change; all "
            "other sense outcomes and examples stay unchanged. Nothing has been "
            "saved yet."
        ),
        embeds=(embed,),
    )


def auto_split_disposition_review_payload(
    preview: SelectiveAddPreview,
    review: DiscordAutoSplitReview,
    *,
    index: int,
    selected_examples: Mapping[str, SelectiveExampleCandidate],
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Describe one sense while retaining family-level disposition feedback."""

    if index < 0 or index >= len(review.dispositions):
        raise ValueError("Auto-Split disposition review index is out of range")
    entry = review.dispositions[index]
    option = preview.option_by_id(entry.option_id)
    counts = auto_split_disposition_counts(review.dispositions)
    review_candidates = auto_split_review_candidates(review, entry.option_id)
    available_review_candidates = available_auto_split_review_candidates(
        review,
        entry.option_id,
        selected_examples,
    )
    selected_sentence_owners = {
        normalize_sentence(example.text): selected_option_id
        for selected_option_id, example in selected_examples.items()
        if selected_option_id != entry.option_id
    }
    selected_candidate: SelectiveExampleCandidate | None = None
    if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
        try:
            selected_candidate = selected_examples[entry.option_id]
        except KeyError as exc:
            raise ValueError(
                "matched Auto-Split sense has no reviewed example"
            ) from exc
    recommended_example_ids = dict(review.recommended_example_ids)
    is_manually_overridden = entry.option_id in review.manually_overridden_option_ids
    is_recommended = (
        selected_candidate is not None
        and entry.option_id in review.recommended_option_ids
        and recommended_example_ids.get(entry.option_id) == selected_candidate.option_id
        and not is_manually_overridden
    )
    if entry.disposition is AutoSplitSenseDisposition.ACTIVE and is_manually_overridden:
        outcome = (
            "Active — manually selected example. Auto-Split did not confirm this "
            "replacement; verify that it matches the sense before saving. Choose "
            "Change Example to pick a different sentence for only this sense."
        )
    elif entry.disposition is AutoSplitSenseDisposition.ACTIVE and is_recommended:
        outcome = (
            "Active — Auto-Split confirmed this reviewed example. Keep Suspended "
            "and Omit meaning are unavailable for confirmed matches; choose Change "
            "Example to replace the sentence for only this sense."
        )
    elif entry.disposition is AutoSplitSenseDisposition.ACTIVE:
        outcome = (
            "Active — you selected an unconfirmed corpus example. "
            "This example was not safe to preselect automatically. Verify that it "
            "matches the sense before saving."
        )
    else:
        if entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW:
            outcome = "Needs review — choose a candidate, suspend, or omit this sense."
        elif entry.disposition is AutoSplitSenseDisposition.SUSPEND:
            outcome = "Suspended — create a definition-complete card with no example."
        else:
            outcome = "Omitted — do not create a card for this visible sense."
    fields = [
        DiscordEmbedFieldSpec(
            "Sense",
            truncate(
                f"{option.pos_label or 'Part of speech unavailable'} — "
                f"{option.definition}",
                1_024,
                display=display,
            ),
        ),
        DiscordEmbedFieldSpec("Current outcome", outcome),
    ]
    if entry.disposition is not AutoSplitSenseDisposition.ACTIVE:
        fields.append(
            DiscordEmbedFieldSpec(
                "Why Auto-Split paused",
                auto_split_abstention_message(entry.reason_code),
            )
        )
    selected_review_candidate_id = ""
    if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
        if selected_candidate is None:
            raise AssertionError("active Auto-Split sense lost its selected example")
        if review_candidates and not is_recommended and not is_manually_overridden:
            selected_review_candidate_id = selected_candidate.option_id
        else:
            fields.append(
                DiscordEmbedFieldSpec(
                    (
                        "Manual example"
                        if is_manually_overridden
                        else "Reviewed example"
                        if is_recommended
                        else "Selected example"
                    ),
                    truncate(selected_candidate.text, 1_024, display=display),
                )
            )
            if selected_candidate.translation.strip():
                fields.append(
                    DiscordEmbedFieldSpec(
                        "Translation",
                        truncate(selected_candidate.translation, 1_024, display=display),
                    )
                )
            fields.append(
                DiscordEmbedFieldSpec(
                    "Source",
                    truncate(
                        _example_source(selected_candidate), 1_024, display=display
                    ),
                )
            )
            if selected_candidate.difficulty_note:
                fields.append(
                    DiscordEmbedFieldSpec(
                        "Difficulty",
                        selected_candidate.difficulty_note,
                    )
                )
            storage_classification = _example_storage_classification(selected_candidate)
            if storage_classification:
                fields.append(
                    DiscordEmbedFieldSpec(
                        "ExampleSource",
                        truncate(storage_classification, 256, display=display),
                    )
                )
    candidate_specs: list[tuple[str, AutoSplitReviewCandidateOption]] = []
    for candidate_index, review_candidate in enumerate(review_candidates, 1):
        selected_owner_id = selected_sentence_owners.get(
            normalize_sentence(review_candidate.example.text)
        )
        selected_suffix = (
            " — selected"
            if review_candidate.example.option_id == selected_review_candidate_id
            else (
                " — already used by Sense "
                f"{preview.option_by_id(selected_owner_id).sense_index}"
                if selected_owner_id is not None
                else ""
            )
        )
        candidate_specs.append(
            (
                f"Candidate {candidate_index}{selected_suffix}",
                review_candidate,
            )
        )
    family_counts_field = DiscordEmbedFieldSpec(
        "Family counts",
        (
            f"Active: {counts.active} · Suspended: {counts.suspended} · "
            f"Needs review: {counts.needs_review} · Omitted: {counts.omitted}"
        ),
    )
    if (
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        and review_candidates
        and not available_review_candidates
    ):
        instructions = (
            "Every displayed candidate is already used by another active sense. "
            "Move that sibling to Suspended or Omitted to free its sentence, or "
            "choose Keep Suspended or Omit meaning here. Nothing has been saved yet."
        )
    elif (
        entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
        and available_review_candidates
    ):
        instructions = (
            "Choose a candidate to apply it and advance, or choose Keep Suspended "
            "or Omit meaning. Nothing is saved until you review the final sense "
            "outcomes and confirm."
        )
    elif entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW:
        instructions = (
            "No review candidates are available for this sense. Choose Keep "
            "Suspended or Omit meaning. Nothing has been saved yet."
        )
    elif counts.needs_review:
        sense_label = "sense" if counts.needs_review == 1 else "senses"
        instructions = (
            f"This sense is resolved. Use Previous or Next to find the remaining "
            f"{counts.needs_review} unresolved {sense_label}. Nothing has been "
            "saved yet."
        )
    elif counts.retained == 0:
        instructions = (
            "All senses are omitted, so there is no card to save. Use Previous "
            "or Next and choose Keep Suspended for at least one sense, or choose "
            "Discard & Choose Manually. Nothing has been saved yet."
        )
    else:
        instructions = (
            "All senses resolved. Review cards opens the final sense-outcome "
            "preview; nothing has been saved yet."
        )
    if entry.disposition is AutoSplitSenseDisposition.OMIT:
        instructions += " This omitted sense will not get a card."
    title = truncate(
        f"Auto-Split Sense {index + 1}/{len(review.dispositions)}: {preview.term}",
        256,
        display=display,
    )
    candidate_fields = tuple(
        DiscordEmbedFieldSpec(name, display.text(candidate.example.text).strip() if display is not None else candidate.example.text.strip())
        for name, candidate in candidate_specs
    )
    if len(fields) + len(candidate_fields) + 1 > MAX_EMBED_FIELDS:
        raise ValueError("Auto-Split review candidates exceed Discord's field limit")
    minimum_embed = DiscordEmbedSpec(
        title=title,
        color=AUTO_SPLIT_REVIEW_COLOR,
        fields=(*fields, *candidate_fields, family_counts_field),
    )
    minimum_chars = embed_char_count(minimum_embed)
    if minimum_chars > TARGET_TOTAL_EMBED_CHARS and candidate_fields:
        sense_field = fields[0]
        removable = max(
            0,
            len(sense_field.value) - MIN_TRIMMED_FIELD_VALUE,
        )
        trim_by = min(minimum_chars - TARGET_TOTAL_EMBED_CHARS, removable)
        if trim_by:
            fields[0] = DiscordEmbedFieldSpec(
                sense_field.name,
                truncate(sense_field.value, len(sense_field.value) - trim_by, display=display),
                inline=sense_field.inline,
            )
            minimum_embed = DiscordEmbedSpec(
                title=title,
                color=AUTO_SPLIT_REVIEW_COLOR,
                fields=(*fields, *candidate_fields, family_counts_field),
            )
            minimum_chars = embed_char_count(minimum_embed)
    if minimum_chars > TARGET_TOTAL_EMBED_CHARS:
        raise ValueError(
            "Auto-Split candidate sentences exceed Discord's review budget"
        )
    metadata_budgets = _candidate_metadata_budgets(
        tuple(candidate for _name, candidate in candidate_specs),
        available_chars=TARGET_TOTAL_EMBED_CHARS - minimum_chars,
        display=display,
    )
    candidate_fields = tuple(
        DiscordEmbedFieldSpec(
            name,
            _review_candidate_field_value(
                candidate, metadata_budget=metadata_budget, display=display
            ),
        )
        for (name, candidate), metadata_budget in zip(
            candidate_specs,
            metadata_budgets,
            strict=True,
        )
    )
    embed = DiscordEmbedSpec(
        title=title,
        color=AUTO_SPLIT_REVIEW_COLOR,
        fields=(*fields, *candidate_fields, family_counts_field),
    )
    if embed_char_count(embed) > TARGET_TOTAL_EMBED_CHARS:
        raise AssertionError("Auto-Split review exceeded its Discord budget")
    return DiscordMessagePayload(
        content=instructions,
        embeds=(embed,),
    )


def auto_split_confirmation_payload(
    preview: SelectiveAddPreview,
    review: DiscordAutoSplitReview,
    *,
    index: int,
    rebuild: bool,
    selected_examples: Mapping[str, SelectiveExampleCandidate],
    selected_pronunciations: Mapping[str, str],
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render one exact save-preview page without dropping family senses."""

    if index < 0 or index >= len(review.dispositions):
        raise ValueError("Auto-Split confirmation preview index is out of range")
    counts = auto_split_disposition_counts(review.dispositions)
    if counts.needs_review:
        raise ValueError("Auto-Split confirmation cannot contain unresolved senses")
    if rebuild:
        preserve = preview.option_by_id(review.preserve_option_id)
        schedule_note = (
            f"Existing schedule: Sense {preserve.sense_index} "
            f"({preserve.pos_label or 'part of speech unavailable'}) keeps it."
        )
    else:
        schedule_note = ""

    entry = review.dispositions[index]
    option = preview.option_by_id(entry.option_id)
    pronunciation = validated_option_pronunciation(
        option,
        selected_pronunciations.get(entry.option_id),
    )
    fields = [
        DiscordEmbedFieldSpec(
            preview.pronunciation_label or "Reading",
            truncate(pronunciation, 256, display=display),
        ),
        DiscordEmbedFieldSpec(
            "Part of speech",
            truncate(option.pos_label or "Part of speech unavailable", 256, display=display),
        ),
        DiscordEmbedFieldSpec(
            "Definition",
            truncate(option.definition, 800, display=display),
        ),
    ]
    if entry.disposition is AutoSplitSenseDisposition.ACTIVE:
        try:
            candidate = selected_examples[entry.option_id]
        except KeyError as exc:
            raise ValueError(
                "matched Auto-Split sense has no reviewed example"
            ) from exc
        is_manually_overridden = (
            entry.option_id in review.manually_overridden_option_ids
        )
        is_recommended = (
            entry.option_id in review.recommended_option_ids
            and dict(review.recommended_example_ids).get(entry.option_id)
            == candidate.option_id
            and not is_manually_overridden
        )
        if is_manually_overridden:
            active_outcome = (
                "Active — this manually selected example will be used and this "
                "card will enter review. Auto-Split did not confirm the replacement, "
                "so verify it before saving."
            )
        elif is_recommended:
            active_outcome = (
                "Active — the Auto-Split-confirmed example will be used and this "
                "card will enter review."
            )
        else:
            active_outcome = (
                "Active — this human-reviewed corpus example will be used and this "
                "card will enter review."
            )
        fields.extend(
            (
                DiscordEmbedFieldSpec(
                    "Outcome",
                    active_outcome,
                ),
                DiscordEmbedFieldSpec(
                    "Example",
                    truncate(candidate.text, 900, display=display),
                ),
                DiscordEmbedFieldSpec(
                    "Translation",
                    truncate(
                        candidate.translation.strip() or "No translation available.",
                        800,
                        display=display,
                    ),
                ),
                DiscordEmbedFieldSpec(
                    "Source",
                    truncate(_example_source(candidate), 256, display=display),
                ),
            )
        )
        storage_classification = _example_storage_classification(candidate)
        if storage_classification:
            fields.append(
                DiscordEmbedFieldSpec(
                    "ExampleSource",
                    truncate(storage_classification, 256, display=display),
                )
            )
    elif entry.disposition is AutoSplitSenseDisposition.SUSPEND:
        fields.extend(
            (
                DiscordEmbedFieldSpec(
                    "Outcome",
                    (
                        "Suspended — this card will be created suspended with "
                        "no example and will stay out of review."
                    ),
                ),
                DiscordEmbedFieldSpec(
                    "Why no example",
                    auto_split_abstention_message(entry.reason_code),
                ),
            )
        )
    else:
        fields.extend(
            (
                DiscordEmbedFieldSpec(
                    "Outcome",
                    "Omitted — no card will be created for this sense.",
                ),
                DiscordEmbedFieldSpec(
                    "Auto-Split feedback",
                    auto_split_abstention_message(entry.reason_code),
                ),
            )
        )
    if rebuild and entry.option_id == review.preserve_option_id:
        fields.append(
            DiscordEmbedFieldSpec(
                "Schedule",
                "This card keeps the existing Anki schedule.",
            )
        )

    content = (
        f"Final sense outcome {index + 1}/{len(review.dispositions)}. Nothing has "
        f"been saved yet. Active: {counts.active} · "
        f"Suspended: {counts.suspended} · Omitted: {counts.omitted}. "
    )
    if index + 1 < len(review.dispositions):
        content += (
            "Use Next to inspect the remaining sense outcomes. Confirm & Save "
            "Auto-Split becomes available on the final sense."
        )
    else:
        content += (
            "You reached the final sense. Use Previous to inspect an earlier "
            "outcome, or choose Confirm & Save Auto-Split."
        )
    if rebuild:
        content = (
            f"{content} {schedule_note} This rebuild changes the existing note "
            "and has no message-level Undo."
        )
    return DiscordMessagePayload(
        content=content,
        embeds=(
            DiscordEmbedSpec(
                title=truncate(
                    f"Sense {index + 1}/{len(review.dispositions)}: {preview.term}",
                    256,
                    display=display,
                ),
                color=AUTO_SPLIT_CONFIRM_COLOR,
                fields=tuple(fields),
            ),
        ),
    )


def auto_split_abstention_message(
    reason_code: AutoSplitReasonCode | None,
) -> str:
    """Map a closed content abstention to stable user-facing feedback."""

    if reason_code is None:
        raise ValueError("an unmatched Auto-Split sense requires a reason")
    try:
        return _ABSTENTION_MESSAGES[reason_code]
    except KeyError as exc:
        raise ValueError("operational Auto-Split failures are not reviewable") from exc
