"""Pure Discord presentation projections for editable notes."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

import html
import re

from anki_builder_app.deck_content.sense_split import split_sense_index
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(value: str) -> str:
    """Return trimmed plain text from one small Anki HTML field."""

    return _HTML_TAG_RE.sub("", html.unescape(value)).strip()


def template_field_value(
    template: CardTemplate,
    fields: dict[str, str],
    field_name: str | None,
) -> str:
    """Resolve an optional field through the active template contract."""

    return template.field_value(fields, field_name)


def truncate_discord_option(value: str, limit: int = 100, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Normalize and truncate text for Discord labels and embed fields."""
    if display is not None:
        value = display.text(value)


    normalized = " ".join(str(value or "").split())
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 3)] + "..."


def state_display_term(state: NoteEditState, card_template: CardTemplate, *, display: ChineseDisplayFormatter | None = None) -> str:
    """Return the most useful user-facing term for one edit state."""

    values = state.template_values(card_template)
    if display is not None and display.language_id == "zh" and display.mode != "both":
        return display.word(values.primary, values.secondary, paired=False)

    return (
        values.primary
        or values.secondary
        or state.display_label
        or state.note_key
        or f"note {state.note_id}"
    )


def note_option_label(state: NoteEditState, card_template: CardTemplate) -> str:
    """Return the compact label for one duplicate-note select option."""

    values = state.template_values(card_template)
    pronunciation_label = card_template.pronunciation_label.casefold()
    part_of_speech = values.part_of_speech or "No POS"
    pronunciation = values.pronunciation or f"no {pronunciation_label}"
    sense_index = split_sense_index(state.note_key)
    if sense_index is None:
        return f"{part_of_speech} \u2014 {pronunciation}"
    return f"Sense {sense_index} - {part_of_speech} - {pronunciation}"


def note_option_description(
    state: NoteEditState,
    card_template: CardTemplate,
    *,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    """Return a Discord-sized plain-text definition for one note option."""

    definition = card_template.field_value(
        state.fields,
        card_template.definition_field,
    )
    plain_definition = strip_html(definition)
    if display is not None:
        plain_definition = display.text(plain_definition)
    if len(plain_definition) > 97:
        return plain_definition[:97] + "..."
    return plain_definition[:100]
