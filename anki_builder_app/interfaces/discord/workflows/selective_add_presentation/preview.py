"""Selective-add preview and progress payload composition."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

from anki_builder_app.interfaces.anki_write_errors import DICTIONARY_FAMILY_CONFLICT_MESSAGE

from collections.abc import Mapping
from dataclasses import dataclass

from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposureState,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStatus,
    SelectiveSenseOption,
    SplitEligibilityCode,
    validated_option_pronunciation,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)

from .evidence import (
    definition_lookup_preview_detail,
    preview_source_field,
    sense_preview_fields,
)
from .options import (
    selected_senses_summary,
    selective_has_existing_family_conflict,
    selective_custom_definition_bundle_indices,
    selective_manual_split_available,
    selective_unsplit_target_states,
    selective_unsplit_write_action,
    selective_write_action,
    sense_option_status,
    truncate,
)
from .pronunciation import (
    preview_pronunciations,
    pronunciation_line,
    pronunciation_provenance_field,
    split_loading_pronunciations,
    unsplit_preview_pronunciations,
    unsplit_pronunciation_warning,
)


COLOR_PREVIEW = 0x2B6CB0


@dataclass(frozen=True)
class PreviewControlPolicy:
    unsplit_label: str
    unsplit_disabled: bool
    save_action: bool
    lookup_label: str
    lookup_disabled: bool
    custom_disabled: bool
    split_disabled: bool
    options_label: str


def preview_control_names(mode: str) -> tuple[str, ...]:
    """Stable first-row ordering, independent of Discord callback objects."""
    if mode == "options":
        return ("lookup_definition", "custom_definition", "cancel")
    if mode == "unsplit":
        return ("add_unsplit", "cancel")
    return ("add_unsplit", "choose_senses", "more_options", "cancel")


def preview_control_policy(
    preview: SelectiveAddPreview, *, mode: str, ambiguous_count: int,
    draft_ready: bool, max_definition_families: int,
) -> PreviewControlPolicy:
    """Project action availability without owning sessions or executing writes."""
    alternate = preview.split_eligibility_code is SplitEligibilityCode.ALTERNATE_FORM_PATCH
    manual = selective_manual_split_available(preview)
    blocked = preview.has_existing_split_cards and (not alternate or preview.has_blocking_split_cards)
    conflict = bool(preview.card_state_snapshot.family_conflicts)
    missing_definition = preview.needs_definition_lookup or (
        preview.definition_lookup is not None and not preview.definition_lookup.has_definition
    )
    custom_definition = preview.definition_override is not None and preview.definition_override.has_definition
    disabled = (
        (missing_definition and not custom_definition)
        or (preview.language_pack_id != "chinese" and ambiguous_count > 4)
        or blocked or conflict
    )
    save_action = False
    if conflict:
        label = "Resolve in /edit"
    elif blocked:
        label = "Use Split by meaning" if manual else "Use /edit"
    else:
        count = len(preview.unsplit_target_identities) or len(selective_unsplit_target_states(preview))
        label = "Keep as one card" if count <= 1 else "Keep meanings together"
        if mode == "unsplit":
            label = "Save card" if count == 1 else f"Save {count} cards"
            save_action = True
            disabled = disabled or not draft_ready
        elif alternate:
            label = "Save alternate form"
            save_action = True
    return PreviewControlPolicy(
        unsplit_label=label,
        unsplit_disabled=disabled,
        save_action=save_action,
        lookup_label="Refresh Definition" if preview.definition_lookup is not None else "Lookup Definition",
        lookup_disabled=not preview.needs_definition_lookup and preview.definition_lookup is None,
        custom_disabled=(alternate or conflict or
                         len(selective_custom_definition_bundle_indices(preview)) > max_definition_families),
        split_disabled=not manual or conflict,
        options_label="Add definition" if preview.needs_definition_lookup else "More options",
    )


def dictionary_match_confirmation_payload(
    confirmation: DictionaryMatchConfirmation,
) -> DiscordMessagePayload:
    """Render an explicit heuristic dictionary-match confirmation."""

    reason_labels = {
        "space-removed": "spaces removed",
        "terminal-punctuation-removed": "terminal punctuation removed",
        "comma-width-changed": "comma width changed",
        "xiehouyu-separator": (
            "space changed to a two-em-dash separator"
        ),
        "morphology-normalized": (
            "normalized to its Japanese dictionary form"
        ),
    }
    embed = DiscordEmbedSpec(
        title="Confirm Dictionary Match",
        description=(
            "The requested text did not match an authoritative "
            "dictionary form. Choose which text should become the "
            "card identity."
        ),
        color=COLOR_PREVIEW,
        fields=(
            DiscordEmbedFieldSpec(
                "Requested",
                confirmation.requested_term,
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                "Suggested",
                confirmation.suggestion.matched_term,
                inline=False,
            ),
            DiscordEmbedFieldSpec(
                "Difference",
                reason_labels[confirmation.suggestion.reason],
                inline=False,
            ),
        ),
    )
    return DiscordMessagePayload(
        content="Confirm the dictionary match before adding.",
        embeds=(embed,),
    )


def selective_preview_payload(
    preview: SelectiveAddPreview, *, display: ChineseDisplayFormatter | None = None
) -> DiscordMessagePayload:
    """Render the first selective-add step."""

    return selective_preview_payload_with_pronunciations(preview, {}, display=display)


def selective_preview_payload_with_pronunciations(
    preview: SelectiveAddPreview,
    bundle_pronunciations: Mapping[int, str],
    *,
    display: ChineseDisplayFormatter | None = None,
    auto_split: bool = False,
) -> DiscordMessagePayload:
    """Render the preview using current unsplit reading choices."""

    alternate_patch = (
        preview.split_eligibility_code
        is SplitEligibilityCode.ALTERNATE_FORM_PATCH
    )
    blocked_alternate_patch = (
        alternate_patch and preview.has_blocking_split_cards
    )
    manual_split_review = (
        not alternate_patch and preview.has_existing_split_cards
    )
    manual_split_available = selective_manual_split_available(preview)
    direct_target_states = selective_unsplit_target_states(preview)
    has_existing_direct_unsplit_target = any(
        entry.is_target and entry.card_state.exists
        for entry in preview.card_state_snapshot.unsplit_cards
    )
    hybrid_existing_family = (
        (
            manual_split_review
            and selective_has_existing_family_conflict(preview)
        )
        or blocked_alternate_patch
    )
    write_action = (
        "Review"
        if manual_split_review or blocked_alternate_patch
        else selective_unsplit_write_action(preview)
    )
    status = preview.card_state_snapshot.status
    if status is SelectiveCardStatus.PENDING:
        detail = (
            "Card status is being checked. You can review definitions and choose "
            "senses now. Save checks Anki before changing any cards; existing "
            "or changed targets may need another review."
        )
    elif status is SelectiveCardStatus.UNAVAILABLE:
        detail = (
            "Card status is unavailable. Your draft is preserved. Retry Card "
            "Status, or press Save to check Anki before changing any cards."
        )
    elif blocked_alternate_patch:
        detail = (
            "The alternate-form patch also resolves to an unsplit target with "
            "existing sense-split siblings. Use `/edit` to inspect and repair "
            "the card family before saving."
        )
    elif preview.card_state_snapshot.family_conflicts:
        detail = DICTIONARY_FAMILY_CONFLICT_MESSAGE
    elif preview.disabled_reason:
        detail = preview.disabled_reason
    elif hybrid_existing_family:
        detail = (
            "Conflicting unsplit and sense-split cards exist for this term. "
            "Neither Add Cards write path is safe. Use `/edit` to inspect "
            "and repair the existing card family first."
        )
    elif preview.has_existing_split_cards:
        detail = (
            "This target conflicts with existing sense-split cards, but no "
            "compatible dictionary senses are available here. Use `/edit` "
            "to inspect and repair the existing card family."
            if not manual_split_available
            else (
                "This term already has sense-split cards. Use Split by meaning "
                "to add or update compatible individual senses. Existing "
                "unsplit families shown below remain separate."
            )
        )
    elif has_existing_direct_unsplit_target:
        recreate_label = (
            "Recreate Card"
            if len(direct_target_states) == 1
            else "Recreate Cards"
        )
        direct_action = {
            "Add": "Add Card",
            "Update": "Update Card",
            "Save": "Save Cards",
            "Recreate": recreate_label,
        }[write_action]
        if write_action == "Recreate":
            detail = (
                "The existing "
                f"{'note has' if len(direct_target_states) == 1 else 'notes have'} "
                "no generated cards. Saving will regenerate them without deleting "
                f"{'the note' if len(direct_target_states) == 1 else 'the notes'}."
            )
        elif write_action == "Save":
            detail = (
                f"{_write_plan_detail(direct_target_states, direct_action)} "
                "Review each Target Card State below before saving."
            )
        else:
            detail = (
                "Keep as one card lets you choose a sentence and update the existing card. Use "
                "`/edit` → existing card → Rebuild Card → Split by meaning to "
                "split it while preserving its schedule."
            )
    elif preview.has_existing_unsplit_cards:
        manual_detail = (
            "Split by meaning offers compatible senses, while blocked senses "
            "must be split through `/edit`."
            if manual_split_available
            else "No compatible split sense is writable here; use `/edit` "
            "to split the existing family."
        )
        detail = (
            "A separate reading or part-of-speech family already exists "
            "unsplit and is shown below. Add Card writes only the Direct "
            f"Unsplit Targets. {manual_detail}"
        )
    elif preview.bundle_definition_overrides:
        direct_action = {
            "Add": "Keep as one card",
            "Update": "Update Card",
            "Save": "Save Cards",
            "Recreate": "Recreate Card",
        }[write_action]
        detail = (
            "Custom definitions are scoped to the labeled card families. "
            "Keep meanings together retains each entry on its own card; Split by meaning "
            "uses each custom line as a separate reviewable sense."
        )
    elif preview.definition_override is not None:
        detail = (
            "Review the custom definition, then save the card if it "
            "looks right."
        )
    elif preview.definition_lookup is not None:
        detail = definition_lookup_preview_detail(
            preview.definition_lookup
        )
    elif preview.needs_definition_lookup:
        detail = (
            "No dictionary definition was found. Open Add definition to look one up or write your own."
        )
    else:
        detail = {
            "Add": "Choose how to add this card.",
            "Update": "Choose how to update this card.",
            "Save": "Choose how to save these cards.",
            "Recreate": (
                "The note still exists, but Anki generated no cards for it. "
                "Use Recreate Card to generate cards in place without deleting the note."
            ),
        }[write_action]
    if auto_split:
        detail = (
            "Auto-Split suggests examples for each sense. Review before saving. "
            "Keep as one card keeps meanings together; Split by meaning lets you select them manually."
        ) + ("\n\n" + detail if status is not SelectiveCardStatus.READY else "")
    warning = "" if auto_split else unsplit_pronunciation_warning(preview)
    if warning:
        detail = f"{warning}\n\n{detail}"
    embed = DiscordEmbedSpec(
        title=preview_title(write_action, preview, display=display),
        description=preview_description(
            preview,
            detail,
            pronunciations=unsplit_preview_pronunciations(
                preview,
                bundle_pronunciations,
            ),
        ),
        color=COLOR_PREVIEW,
        fields=tuple(preview_fields(preview, display=display)),
    )
    return DiscordMessagePayload(
        content=f"{write_action} {preview_content_label(preview)}",
        embeds=(embed,),
    )


def selective_definition_lookup_loading_payload(
    preview: SelectiveAddPreview, *, display: ChineseDisplayFormatter | None = None
) -> DiscordMessagePayload:
    """Render definition-evidence lookup progress."""

    embed = DiscordEmbedSpec(
        title=preview_title(
            "Looking Up Definition", preview, separator=": ", display=display
        ),
        description=preview_description(
            preview,
            "Searching exact zhwiki evidence and synthesizing a definition.",
        ),
        color=COLOR_PREVIEW,
    )
    return DiscordMessagePayload(
        content=(
            "Looking up definition evidence for "
            f"{preview_content_label(preview)}."
        ),
        embeds=(embed,),
    )


def selective_sense_selection_payload(
    preview: SelectiveAddPreview,
    *,
    selected_option_ids: tuple[str, ...] = (),
    content: str = ("Select one or more senses, then Continue to choose examples."),
    auto_split_exposure: AutoSplitExposureDecision | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render split-sense selection."""

    if (
        auto_split_exposure is not None
        and auto_split_exposure.state is AutoSplitExposureState.DISABLED
    ):
        content = f"{content} {auto_split_exposure.explanation}"

    fields = [
        DiscordEmbedFieldSpec(
            "Selected Senses",
            selected_senses_summary(preview, selected_option_ids, display=display),
            inline=False,
        )
    ]
    fields.extend(
        preview_fields(preview, include_direct_unsplit_targets=False, display=display)
    )
    embed = DiscordEmbedSpec(
        title=preview_title("Select Senses", preview, separator=": ", display=display),
        description=preview_description(preview, content),
        color=COLOR_PREVIEW,
        fields=tuple(fields),
    )
    return DiscordMessagePayload(content=content, embeds=(embed,))


def selective_example_lookup_loading_payload(
    preview: SelectiveAddPreview,
    selected_option_ids: tuple[str, ...],
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render example lookup progress."""

    selected_count = len(selected_option_ids)
    plural = "sense" if selected_count == 1 else "senses"
    embed = DiscordEmbedSpec(
        title=preview_title(
            "Looking Up Examples", preview, separator=": ", display=display
        ),
        description=preview_description(
            preview,
            f"Searching examples for {selected_count} selected {plural}.",
            options=options_for_ids(
                preview,
                selected_option_ids,
            ),
        ),
        color=COLOR_PREVIEW,
        fields=(
            DiscordEmbedFieldSpec(
                "Sources",
                "All enabled /edit example sources, then Tatoeba fallback.",
                inline=False,
            ),
        ),
    )
    return DiscordMessagePayload(
        content=(
            f"Looking up examples for {selected_count} selected "
            f"{plural}."
        ),
        embeds=(embed,),
    )


def selective_llm_example_loading_payload(
    preview: SelectiveAddPreview,
    option: SelectiveSenseOption,
    pronunciation: str | None = None,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render explicit LLM example generation progress."""

    embed = DiscordEmbedSpec(
        title=preview_title(
            "Generating examples…", preview, separator=": ", display=display
        ),
        description=option_description(
            preview,
            option,
            pronunciation=pronunciation,
        ),
        color=COLOR_PREVIEW,
    )
    return DiscordMessagePayload(
        content="Generating examples… You can choose a sentence when they are ready.",
        embeds=(embed,),
    )


def selective_split_add_loading_payload(
    preview: SelectiveAddPreview,
    selected_option_ids: tuple[str, ...],
    sense_pronunciations: Mapping[str, str] | None = None,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Render selected split-card write progress."""

    selected_options = options_for_ids(preview, selected_option_ids)
    selected_count = len(selected_options)
    plural = "card" if selected_count == 1 else "cards"
    action = selective_write_action(selected_options)
    write_plan = selective_split_write_plan(selected_options)
    progressive = {
        "Add": "Adding",
        "Update": "Updating",
        "Save": "Saving",
        "Recreate": "Recreating",
    }[action]
    suspension_note = (
        " Existing suspended cards remain suspended."
        if any(
            option.card_state
            in {
                SelectiveCardState.EXISTING_SUSPENDED,
                SelectiveCardState.EXISTING_MIXED,
            }
            for option in selected_options
        )
        else ""
    )
    embed = DiscordEmbedSpec(
        title=preview_title(
            f"{progressive} Split Cards", preview, separator=": ", display=display
        ),
        description=preview_description(
            preview,
            f"Writing {selected_count} selected split {plural} to Anki."
            f"{' ' + write_plan if write_plan else ''}"
            f"{suspension_note}",
            pronunciations=split_loading_pronunciations(
                preview,
                selected_option_ids,
                sense_pronunciations or {},
            ),
        ),
        color=COLOR_PREVIEW,
    )
    return DiscordMessagePayload(
        content=f"{progressive} {selected_count} split {plural}.",
        embeds=(embed,),
    )


def selective_unsplit_add_loading_payload(
    preview: SelectiveAddPreview,
) -> DiscordMessagePayload:
    """Render exact direct-write work while an unsplit save is running."""

    states = selective_unsplit_target_states(preview)
    count = len(states)
    action = selective_unsplit_write_action(preview)
    plural = "target" if count == 1 else "targets"
    progressive = {
        "Add": "Adding",
        "Update": "Updating",
        "Save": "Saving",
        "Recreate": "Recreating",
    }[action]
    plan = (
        _write_plan_detail(states, "Save Cards")
        if action == "Save"
        else ""
    )
    if action == "Recreate":
        notes = "note" if count == 1 else "notes"
        plan = (
            f"Generating cards in place for {count} existing {notes} with no "
            "cards."
        )
    return DiscordMessagePayload(
        content=(
            f"{progressive} {count or 1} card "
            f"{plural if count else 'target'}."
            f"{' ' + plan if plan else ''}"
        )
    )


def selective_split_write_plan(
    options: tuple[SelectiveSenseOption, ...],
) -> str:
    """Explain heterogeneous split persistence before the user confirms it."""

    states = tuple(option.card_state for option in options)
    action = selective_write_action(options)
    if action == "Recreate":
        count = len(states)
        notes = "note" if count == 1 else "notes"
        return (
            f"Recreate Split Cards will generate cards in place for {count} "
            f"existing {notes} with no cards."
        )
    if action != "Save":
        return ""
    return _write_plan_detail(states, "Save Split Cards")


def _write_plan_detail(
    states: tuple[SelectiveCardState, ...],
    action_label: str,
) -> str:
    """Describe add, update, and card-recreation work in one bounded sentence."""

    add_count = sum(state is SelectiveCardState.NEW for state in states)
    recreate_count = sum(
        state is SelectiveCardState.EXISTING_NO_CARDS for state in states
    )
    update_count = len(states) - add_count - recreate_count
    operations: list[str] = []
    if add_count:
        operations.append(
            f"add {add_count} new {'card' if add_count == 1 else 'cards'}"
        )
    if update_count:
        operations.append(
            "update "
            f"{update_count} existing "
            f"{'card' if update_count == 1 else 'cards'}"
        )
    if recreate_count:
        operations.append(
            "recreate cards for "
            f"{recreate_count} existing "
            f"{'note' if recreate_count == 1 else 'notes'} with no cards"
        )
    if not operations:
        return f"{action_label} has no selected card changes."
    if len(operations) == 1:
        joined = operations[0]
    elif len(operations) == 2:
        joined = " and ".join(operations)
    else:
        joined = ", ".join(operations[:-1]) + f", and {operations[-1]}"
    return f"{action_label} will {joined}."


def preview_content_label(preview: SelectiveAddPreview) -> str:
    """Return the primary card label for message content."""

    return preview.primary or preview.term


def preview_card_label(preview: SelectiveAddPreview, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Return the combined primary/secondary display label."""
    if display is not None and display.language_id == "zh" and display.mode != "both":
        return display.word(preview.primary or preview.term, preview.secondary)


    label = preview_content_label(preview)
    if preview.secondary and preview.secondary != preview.primary:
        return f"{label} / {preview.secondary}"
    return label


def preview_title(
    prefix: str,
    preview: SelectiveAddPreview,
    *,
    separator: str = " ",
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Render a bounded preview title."""

    return truncate(
        f"{prefix}{separator}{preview_card_label(preview, display=display)}",
        256,
        display=display,
    )


def preview_description(
    preview: SelectiveAddPreview,
    detail: str,
    *,
    options: tuple[SelectiveSenseOption, ...] | None = None,
    pronunciations: tuple[str, ...] | None = None,
) -> str:
    """Render pronunciation context plus one workflow detail."""

    if pronunciations is None:
        pronunciations = preview_pronunciations(
            preview,
            options=options,
        )
    parts = [
        pronunciation_line(
            preview.pronunciation_label,
            pronunciations,
        ),
        detail,
    ]
    return "\n".join(part for part in parts if part)


def option_description(
    preview: SelectiveAddPreview,
    option: SelectiveSenseOption,
    *,
    pronunciation: str | None = None,
) -> str:
    """Render one sense description with its selected pronunciation."""

    detail = (
        f"{sense_option_status(option)} · {option.pos_label or 'POS'} sense "
        f"{option.sense_index}: {option.definition}"
    )
    selected = validated_option_pronunciation(
        option,
        pronunciation,
    )
    return preview_description(
        preview,
        detail,
        pronunciations=(selected,),
    )


def option_description_with_override(
    preview: SelectiveAddPreview,
    option: SelectiveSenseOption,
    override: DefinitionOverride | None,
    *,
    pronunciation: str | None = None,
) -> str:
    """Render one sense with an optional custom definition."""

    if override is None:
        return option_description(
            preview,
            option,
            pronunciation=pronunciation,
        )
    override = normalize_definition_override(override)
    source = override.source or DEFAULT_CUSTOM_DEFINITION_SOURCE
    detail = (
        f"{sense_option_status(option)} · "
        f"{option.pos_label or 'POS'} sense {option.sense_index}: "
        f"{override.definition} (custom source: {source})"
    )
    selected = validated_option_pronunciation(
        option,
        pronunciation,
    )
    return preview_description(
        preview,
        detail,
        pronunciations=(selected,),
    )


def options_for_ids(
    preview: SelectiveAddPreview,
    option_ids: tuple[str, ...],
) -> tuple[SelectiveSenseOption, ...]:
    """Resolve selected sense ids in stable request order."""

    return tuple(
        preview.option_by_id(option_id) for option_id in option_ids
    )


def preview_fields(
    preview: SelectiveAddPreview,
    *,
    include_direct_unsplit_targets: bool = True,
    display: ChineseDisplayFormatter | None = None,
) -> list[DiscordEmbedFieldSpec]:
    """Return pronunciation, sense, and source fields in display order."""

    fields: list[DiscordEmbedFieldSpec] = []
    fields.append(DiscordEmbedFieldSpec(
        "Card Status",
        {
            SelectiveCardStatus.PENDING: "Checking local collection. No AnkiWeb sync is performed for previews.",
            SelectiveCardStatus.READY: "Local collection state. Save synchronizes and checks again before writing.",
            SelectiveCardStatus.UNAVAILABLE: "Anki status unavailable. Your draft is preserved; retry the status check or Save.",
        }[preview.card_state_snapshot.status],
    ))
    pronunciation_field = pronunciation_provenance_field(preview)
    if pronunciation_field is not None:
        fields.append(pronunciation_field)
    fields.extend(
        sense_preview_fields(
            preview,
            include_direct_unsplit_targets=include_direct_unsplit_targets,
            display=display,
        )
    )
    source_field = preview_source_field(preview)
    if source_field is not None:
        fields.append(source_field)
    return fields
