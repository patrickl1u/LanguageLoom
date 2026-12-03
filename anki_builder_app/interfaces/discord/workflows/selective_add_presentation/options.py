"""Bounded labels and descriptions for selective-add options."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from collections.abc import Mapping

from anki_builder_app.deck_content.schema import note_key_etymology, parse_note_key, replace_note_key_reading
from anki_builder_app.deck_content.sense_split import (
    equivalent_base_note_keys,
    equivalent_sense_note_keys,
    is_strict_sense_key,
    split_family_base_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStatus,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
    SplitEligibilityCode,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    MAX_CONTENT_LENGTH,
)


EMPTY_SENSE_DEFINITION = "No definition available"
SELECTED_SENSE_SUMMARY_LIMIT = 8
SELECTED_SENSE_SUMMARY_LINE_LIMIT = 110


def selective_card_state_status(state: SelectiveCardState) -> str:
    """Return the exact user-facing label for one captured Anki state."""

    return {
        SelectiveCardState.UNKNOWN: "Not checked",
        SelectiveCardState.NEW: "New",
        SelectiveCardState.EXISTING_UNSUSPENDED: "Existing · Unsuspended",
        SelectiveCardState.EXISTING_SUSPENDED: "Existing · Suspended",
        SelectiveCardState.EXISTING_MIXED: "Existing · Mixed",
        SelectiveCardState.EXISTING_NO_CARDS: "Existing · No cards",
    }[state]


def sense_option_status(option: SelectiveSenseOption) -> str:
    """Return the exact preview-time Anki state for one selective sense."""

    return selective_card_state_status(option.card_state)


def selective_write_action(options: tuple[SelectiveSenseOption, ...]) -> str:
    """Return the explicit persistence action for one selected option family."""

    states = tuple(option.card_state for option in options)
    return _write_action_for_states(states)


def selective_write_requires_recreate(
    options: tuple[SelectiveSenseOption, ...],
) -> bool:
    """Return whether saving must regenerate cards for any existing note."""

    return any(
        option.card_state is SelectiveCardState.EXISTING_NO_CARDS
        for option in options
    )


def selective_unsplit_target_states(
    preview: SelectiveAddPreview,
) -> tuple[SelectiveCardState, ...]:
    """Return exact direct-write states in deterministic preview order."""

    snapshot = preview.card_state_snapshot
    targets = (
        (*snapshot.split_cards, *snapshot.unsplit_cards)
        if preview.split_eligibility_code
        is SplitEligibilityCode.ALTERNATE_FORM_PATCH
        else snapshot.unsplit_cards
    )
    return tuple(
        entry.card_state for entry in targets if entry.is_target
    )


def selective_unsplit_requires_recreate(preview: SelectiveAddPreview) -> bool:
    """Return whether an unsplit save must regenerate any missing cards."""

    return (
        SelectiveCardState.EXISTING_NO_CARDS
        in selective_unsplit_target_states(preview)
    )


def _write_action_for_states(
    states: tuple[SelectiveCardState, ...],
) -> str:
    """Keep pure operations explicit and label heterogeneous work as Save."""

    if not states:
        return "Add"
    if all(state is SelectiveCardState.NEW for state in states):
        return "Add"
    if all(
        state is SelectiveCardState.EXISTING_NO_CARDS
        for state in states
    ):
        return "Recreate"
    if (
        SelectiveCardState.EXISTING_NO_CARDS not in states
        and all(state.exists for state in states)
    ):
        return "Update"
    return "Save"


def selective_unsplit_write_action(preview: SelectiveAddPreview) -> str:
    """Return the explicit persistence action for unsplit note families."""

    if preview.card_state_snapshot.status is not SelectiveCardStatus.READY:
        return "Save"
    return _write_action_for_states(selective_unsplit_target_states(preview))


def selective_manual_split_options(
    preview: SelectiveAddPreview,
) -> tuple[SelectiveSenseOption, ...]:
    """Return options whose exact base family can use split persistence."""

    return tuple(
        option
        for option in preview.options
        if not selective_manual_split_conflicts(preview, option)
    )


def selective_bundle_options(
    preview: SelectiveAddPreview,
    bundle_index: int,
) -> tuple[SelectiveSenseOption, ...]:
    """Return the visible senses owned by one exact dictionary bundle."""

    if bundle_index < 0 or bundle_index >= len(preview.bundles):
        raise ValueError("custom definition bundle index is out of range")
    return tuple(
        option
        for option in preview.options
        if option.bundle_index == bundle_index
    )


def selective_custom_definition_bundle_indices(
    preview: SelectiveAddPreview,
) -> tuple[int, ...]:
    """Return dictionary families that have visible editable definitions."""

    return tuple(
        dict.fromkeys(option.bundle_index for option in preview.options)
    )


def selective_bundle_existing_card_states(
    preview: SelectiveAddPreview,
    bundle_index: int,
    *,
    bundle_pronunciations: Mapping[int, str] | None = None,
) -> tuple[SelectiveCardState, ...]:
    """Return exact existing card states for one POS/reading family."""

    options = selective_bundle_options(preview, bundle_index)
    bundle = preview.bundles[bundle_index]
    selected_pronunciation = (
        (bundle_pronunciations or {}).get(bundle_index)
        or bundle.pronunciation
        or preview.seed_pronunciation
    ).strip()
    base_keys = {
        equivalent
        for option in options
        for equivalent in equivalent_base_note_keys(
            _base_key_with_pronunciation(
                option.base_note_key,
                selected_pronunciation,
            )
        )
    }
    states: list[SelectiveCardState] = [
        option.card_state
        for option in options
        if option.card_state.exists
        and base_keys.intersection(
            equivalent_base_note_keys(option.base_note_key)
        )
    ]
    for entry in (
        *preview.card_state_snapshot.unsplit_cards,
        *preview.card_state_snapshot.split_cards,
    ):
        if not entry.card_state.exists:
            continue
        entry_base = (
            split_family_base_key(entry.note_key)
            if is_strict_sense_key(entry.note_key)
            else entry.note_key
        )
        if base_keys.intersection(equivalent_base_note_keys(entry_base)):
            states.append(entry.card_state)
    return tuple(dict.fromkeys(states))


def selective_bundle_requires_edit(
    preview: SelectiveAddPreview,
    bundle_index: int,
    *,
    bundle_pronunciations: Mapping[int, str] | None = None,
) -> bool:
    """Return whether family restructuring belongs in the edit workflow."""

    return bool(
        selective_bundle_existing_card_states(
            preview,
            bundle_index,
            bundle_pronunciations=bundle_pronunciations,
        )
    )


def _base_key_with_pronunciation(
    base_note_key: str,
    pronunciation: str,
) -> str:
    """Retarget a template-native base key without changing POS identity."""

    return replace_note_key_reading(base_note_key, pronunciation) if pronunciation and parse_note_key(base_note_key) else base_note_key


def selective_manual_split_conflicts(
    preview: SelectiveAddPreview,
    option: SelectiveSenseOption,
) -> tuple[SelectiveCardStateEntry, ...]:
    """Return exact existing unsplit notes that block one split option."""

    option_base_keys = set(equivalent_base_note_keys(option.base_note_key))
    allowed_target_keys = set(equivalent_sense_note_keys(option.note_key))
    return tuple(
        entry
        for entry in preview.card_state_snapshot.existing_unsplit_cards
        if (
            option_base_keys.intersection(
                equivalent_base_note_keys(entry.note_key)
            )
            - allowed_target_keys
        )
    )


def selective_manual_split_blocked_options(
    preview: SelectiveAddPreview,
) -> tuple[SelectiveSenseOption, ...]:
    """Return senses that require an explicit unsplit-to-split migration."""

    return tuple(
        option
        for option in preview.options
        if selective_manual_split_conflicts(preview, option)
    )


def selective_manual_split_block_reason(
    preview: SelectiveAddPreview,
    option: SelectiveSenseOption,
) -> str:
    """Explain the exact existing family that blocks one manual sense."""

    conflicts = selective_manual_split_conflicts(preview, option)
    if not conflicts:
        return ""
    state = selective_card_state_status(conflicts[0].card_state)
    reading = option.pronunciation.strip() or "no reading"
    return (
        f"{state} unsplit {option.pos_label or 'POS'} family at "
        f"{reading}; use /edit to split it"
    )


def selective_has_existing_family_conflict(
    preview: SelectiveAddPreview,
) -> bool:
    """Return whether existing split and unsplit notes share one base family."""

    unsplit_base_keys = {
        key
        for entry in preview.card_state_snapshot.existing_unsplit_cards
        for key in equivalent_base_note_keys(entry.note_key)
    }
    return any(
        is_strict_sense_key(entry.note_key)
        and bool(
            unsplit_base_keys.intersection(
                equivalent_base_note_keys(
                    split_family_base_key(entry.note_key)
                )
            )
        )
        for entry in preview.card_state_snapshot.existing_split_cards
    )


def selective_manual_split_available(preview: SelectiveAddPreview) -> bool:
    """Return whether this preview can safely route to manual selection."""

    return (
        preview.split_eligibility_code is SplitEligibilityCode.ELIGIBLE
        and not preview.card_state_snapshot.family_conflicts
        and not selective_has_existing_family_conflict(preview)
        and bool(selective_manual_split_options(preview))
    )


def sense_option_label(option: SelectiveSenseOption, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Return a bounded Discord select label for one sense."""

    pos_label = normalize_option_text(option.pos_label) or "POS"
    etymology = note_key_etymology(option.dictionary_base_note_key or option.base_note_key)
    if etymology:
        pos_label += f" · Etymology {etymology} ·"
    return truncate(
        f"{sense_option_status(option)} · "
        f"{pos_label} {option.sense_index} · "
        f"{sense_option_definition(option)}",
        100,
        display=display,
    )


def sense_option_description(option: SelectiveSenseOption, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Return a bounded Discord select description for one sense."""

    return truncate(sense_option_definition(option), 100, display=display)


def sense_option_definition(option: SelectiveSenseOption) -> str:
    """Return one normalized definition with a defensive display fallback."""

    return normalize_option_text(option.definition) or EMPTY_SENSE_DEFINITION


def selected_senses_summary(
    preview: SelectiveAddPreview,
    selected_option_ids: tuple[str, ...],
    *,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Summarize selected senses in stable preview order within Discord limits."""

    selected_ids = set(selected_option_ids)
    selected = tuple(
        option for option in preview.options if option.option_id in selected_ids
    )
    if not selected:
        return "None selected."
    lines = [
        truncate(
            f"{normalize_option_text(option.pos_label) or 'POS'} sense "
            f"{option.sense_index}: {sense_option_definition(option)}",
            SELECTED_SENSE_SUMMARY_LINE_LIMIT,
            display=display,
        )
        for option in selected[:SELECTED_SENSE_SUMMARY_LIMIT]
    ]
    hidden_count = len(selected) - len(lines)
    if hidden_count:
        lines.append(f"… and {hidden_count} more")
    return "\n".join(lines)


def selected_senses_content(
    content: str,
    preview: SelectiveAddPreview,
    selected_option_ids: tuple[str, ...],
    *,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Append a selected-sense summary while preserving Discord's budget."""

    summary = (
        "**Selected Senses**\n"
        f"{selected_senses_summary(preview, selected_option_ids, display=display)}"
    )
    separator = "\n\n"
    available_content = MAX_CONTENT_LENGTH - len(separator) - len(summary)
    return f"{truncate(content, available_content, display=display)}{separator}{summary}"


def example_option_label(example: SelectiveExampleCandidate, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Return a bounded Discord select label for one example."""

    return truncate(example.text, 100, display=display)


def example_option_description(
    example: SelectiveExampleCandidate,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Return a bounded translation and source description for one example."""

    source = (
        example.example_flag
        or example.source_label
        or example.example_source
        or example.source_filter
    )
    if example.translation:
        return truncate(f"{example.translation} | Source: {source}", 100, display=display)
    return truncate(f"Source: {source}", 100, display=display)


def truncate(value: str, limit: int, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Truncate a string to a fixed Discord limit."""
    if display is not None:
        value = display.text(value)


    value = str(value or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)].rstrip() + "..."


def normalize_option_text(value: object) -> str:
    """Collapse display-only whitespace without changing stored definitions."""

    return " ".join(str(value or "").split())
