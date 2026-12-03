"""Pure Discord presentation projections for rebuild workflows."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

import discord

from anki_builder_app.deck_content.sense_split import is_strict_sense_key
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    SelectiveAddPreview,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordEmbedFieldSpec,
    DiscordEmbedSpec,
    DiscordMessagePayload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    strip_html,
    template_field_value,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    selective_card_state_fields,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    sense_option_status,
)


def should_prompt_rebuild_split(
    state: NoteEditState,
    preview: SelectiveAddPreview,
) -> bool:
    """Return whether an unsplit rebuild has multiple selectable senses."""

    if is_strict_sense_key(state.note_key):
        return False
    if preview.disabled_reason:
        return False
    return len(preview.options) > 1


def rebuild_split_prompt_payload(
    word: str,
    preview: SelectiveAddPreview,
    schedule_summary: CardScheduleSummary,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> DiscordMessagePayload:
    """Return the first rebuild split prompt payload."""

    options = preview.options
    option_lines = [
        f"{option.pos_label or 'POS'} sense {option.sense_index}: "
        f"[{sense_option_status(option)}] {option.definition}"
        for option in options[:8]
    ]
    if len(options) > len(option_lines):
        option_lines.append(f"... and {len(options) - len(option_lines)} more")
    fields = [
        DiscordEmbedFieldSpec(
            "Senses",
            "\n".join(option_lines) or "No split senses found.",
            inline=False,
        ),
        DiscordEmbedFieldSpec(
            "Schedule",
            _schedule_summary_label(schedule_summary),
            inline=False,
        ),
    ]
    fields.extend(
        selective_card_state_fields(
            preview, include_target_states=False, display=display
        )
    )
    embed = DiscordEmbedSpec(
        title=f"Split Rebuild: {word}",
        description=(
            "Choose which senses to create. Unselected senses are not created "
            "and can be added later."
        ),
        fields=tuple(fields),
    )
    return DiscordMessagePayload(
        content=f"Rebuild can split {word} into multiple senses.",
        embeds=(embed,),
    )


def rebuild_preview_lines(
    word: str,
    state: NoteEditState,
    preview: RebuildPreview,
    template: CardTemplate,
) -> list[str]:
    """Return human-readable rebuild preview lines."""

    new_fields = preview.fields
    values = state.template_values(template)
    pronunciation_field = template.edit_state_fields.pronunciation
    pronunciation_label = template.pronunciation_label
    old_definition = strip_html(
        template_field_value(
            template,
            state.fields,
            template.definition_field,
        )
    )[:150]
    new_definition = strip_html(
        template_field_value(
            template,
            new_fields,
            template.definition_field,
        )
    )[:150]
    new_pronunciation = template.field_value(new_fields, pronunciation_field)
    alt_forms = template_field_value(template, new_fields, template.alt_forms_field)
    return [
        f"**Preview for {word}** ({values.part_of_speech or 'no POS'})",
        (
            f"{pronunciation_label}: `{values.pronunciation}` "
            f"\u2192 `{new_pronunciation}`"
        ),
        f"Definition was: {old_definition}",
        f"Definition now: {new_definition}",
        f"AltForms: {alt_forms}",
        f"Word audio: {'ready' if preview.word_audio_path else 'not generated'}  "
        f"Sentence audio: {'ready' if preview.sentence_audio_path else 'not generated'}",
    ]


def rebuild_preview_files(preview: RebuildPreview) -> list[discord.File]:
    """Return Discord file attachments for generated rebuild audio."""

    files = []
    if preview.word_audio_path and preview.word_audio_path.exists():
        files.append(
            discord.File(
                preview.word_audio_path,
                filename=f"word_{preview.word_audio_path.name}",
            )
        )
    if preview.sentence_audio_path and preview.sentence_audio_path.exists():
        files.append(
            discord.File(
                preview.sentence_audio_path,
                filename=f"sentence_{preview.sentence_audio_path.name}",
            )
        )
    return files


def _schedule_summary_label(summary: CardScheduleSummary) -> str:
    if not summary.card_ids:
        return "No Anki cards found for the current note."
    if summary.studied:
        plural = "card" if summary.card_count == 1 else "cards"
        return (
            f"Preserve schedule from {summary.card_count} {plural}: "
            f"{summary.total_reps} review(s), max interval "
            f"{summary.max_interval} day(s)."
        )
    return "The current card has no review history yet."
