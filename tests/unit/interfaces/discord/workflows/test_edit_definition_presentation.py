"""Tests for reviewed-definition Discord presentation."""

from __future__ import annotations

import unittest

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.workflows.edit_definition_presentation import (
    definition_update_preview_payload,
)


class EditDefinitionPresentationTests(unittest.TestCase):
    def test_payload_compares_current_and_normalized_new_definition(self) -> None:
        template = ChineseVocabTemplate()
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={
                "Traditional": "trad",
                "Definition": "<b>old &amp; current</b>",
                "DefinitionSource": "dictionary",
            },
            template_id=template.template_id,
        )

        payload = definition_update_preview_payload(
            state,
            template,
            DefinitionOverride(
                "  new   definition  ",
                source="",
            ),
        )

        self.assertEqual(payload.content, "Review definition update.")
        self.assertEqual(payload.embeds[0].title, "Definition Update: trad")
        self.assertEqual(
            [(field.name, field.value) for field in payload.embeds[0].fields],
            [
                ("Current Definition", "old & current"),
                ("Current Source", "dictionary"),
                ("New Definition", "new definition"),
                ("New Source", "custom"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
