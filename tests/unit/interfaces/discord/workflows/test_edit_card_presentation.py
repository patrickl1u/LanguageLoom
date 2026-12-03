"""Tests for editable-note Discord presentation projections."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    note_option_description,
    note_option_label,
    state_display_term,
    strip_html,
    template_field_value,
    truncate_discord_option,
)


class EditCardPresentationTests(unittest.TestCase):
    def test_option_projection_uses_template_fields_and_strict_sense_index(self) -> None:
        template = ChineseVocabTemplate()
        state = _state(
            note_id=1,
            note_key="trad\u241fsimp\u241fverb\u241freading\u241fs3",
            definition="<b>" + "x" * 120 + "</b>",
        )

        self.assertEqual(state_display_term(state, template), "trad")
        self.assertEqual(
            note_option_label(state, template),
            "Sense 3 - Verb - reading",
        )
        self.assertEqual(
            note_option_description(state, template),
            "x" * 97 + "...",
        )

        unsplit = _state(note_id=2, note_key="key", definition="plain")
        self.assertEqual(note_option_label(unsplit, template), "Verb \u2014 reading")
        self.assertEqual(note_option_description(unsplit, template), "plain")

        state.fields["Pinyin"] = "x\u012bn&#x27;\u0101nl\u01d0d\u00e9"
        self.assertEqual(
            note_option_label(state, template),
            "Sense 3 - Verb - x\u012bn'\u0101nl\u01d0d\u00e9",
        )

    def test_shared_field_and_text_projections_are_template_aware(self) -> None:
        template = ChineseVocabTemplate()
        fields = {"Traditional": "trad"}

        self.assertEqual(strip_html("&lt;b&gt;text&lt;/b&gt;"), "text")
        self.assertEqual(
            template_field_value(template, fields, "Traditional"),
            "trad",
        )
        self.assertEqual(template_field_value(template, fields, None), "")
        self.assertEqual(truncate_discord_option("  a   b  "), "a b")
        self.assertEqual(truncate_discord_option("x" * 101), "x" * 97 + "...")


def _state(
    *,
    note_id: int,
    note_key: str,
    definition: str,
) -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=note_id,
        note_key=note_key,
        revision="test-revision",
        fields={
            "NoteKey": note_key,
            "Traditional": "trad",
            "Simplified": "simp",
            "POS": "Verb",
            "Pinyin": "reading",
            "Definition": definition,
            "DefinitionSource": "dictionary",
        },
        template_id=template.template_id,
    )


if __name__ == "__main__":
    unittest.main()
