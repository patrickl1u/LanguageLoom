"""Interface-neutral editable note state and formatting."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from anki_builder_app.deck_content.templates import CardTemplate, ParsedTemplateFields

_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class NoteEditState:
    """Current editable Anki field state for one note."""

    note_id: int
    note_key: str
    fields: dict[str, str]
    revision: str
    profile_id: str = ""
    template_id: str = ""
    display_label: str = ""

    @classmethod
    def from_template(
        cls,
        *,
        note_id: int,
        fields: dict[str, str],
        revision: str,
        card_template: CardTemplate,
        profile_id: str = "",
    ) -> "NoteEditState":
        """Build edit state for an existing note using template field parsing."""

        parsed = card_template.parse_existing_fields(fields)
        return cls(
            note_id=note_id,
            note_key=parsed.note_key,
            fields=dict(fields),
            revision=revision,
            profile_id=profile_id,
            template_id=card_template.template_id,
            display_label=parsed.display_label,
        )

    def fields_for_template(self, card_template: CardTemplate) -> dict[str, str]:
        """Return stored fields plus the generic note key for template rendering."""

        fields = dict(self.fields)
        if card_template.note_key_field and self.note_key and not fields.get(card_template.note_key_field):
            fields[card_template.note_key_field] = self.note_key
        return fields

    def template_values(self, card_template: CardTemplate) -> ParsedTemplateFields:
        """Return current template-derived values for this edit state."""

        return card_template.parse_existing_fields(self.fields_for_template(card_template))


def strip_html(text: str) -> str:
    """Return plain text from an HTML-ish Anki field."""

    return _TAG_RE.sub("", html.unescape(text)).strip()


def format_edit_card(state: NoteEditState, card_template: CardTemplate) -> str:
    """Return template-rendered text summarizing an editable card."""

    return card_template.render_edit_card(state.fields_for_template(card_template))
