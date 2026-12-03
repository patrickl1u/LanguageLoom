"""Tests for profile-scoped edit-note queries and presentation."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.repository_sessions import FixedRepositorySessions


class EditNoteQueryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repository = Mock()
        self.repository.profile = StudyProfile(
            profile_id="test-chinese",
            display_name="Test Chinese",
            anki_runtime_id="primary",
            deck_name="Chinese::Test",
            model_name="Chinese Test Model",
            language_pack_id="chinese",
            card_template_id="chinese-vocab-v1",
        )
        self.repository_sessions = FixedRepositorySessions(self.repository)
        self.template = ChineseVocabTemplate()
        self.query = EditNoteQueryService(
            repository_sessions=self.repository_sessions,
            card_template=self.template,
            language_pack=chinese_language_pack(),
        )

    def test_presentation_does_not_open_an_anki_repository_session(self) -> None:
        state = _state()

        self.assertIs(self.query.card_template_for_state(state), self.template)
        self.assertEqual(self.query.template_values(state).primary, "\u518d\u898b")
        self.assertIn("goodbye", self.query.format_edit_card(state))

        self.assertEqual(self.repository_sessions.open_count, 0)

    def test_lookup_opens_one_bounded_repository_session(self) -> None:
        self.repository.find_note_ids_by_model_field.return_value = [101]
        self.repository.notes_info.return_value = [_note_info(101)]

        notes = self.query.find_notes_by_lookup_term("\u518d\u898b")

        self.assertEqual([note.note_id for note in notes], [101])
        self.assertEqual(self.repository_sessions.open_count, 1)


def _state() -> NoteEditState:
    return NoteEditState(
        note_id=101,
        note_key="\u518d\u898b\u241f\u518d\u89c1\u241fintj\u241fz\u00e0iji\u00e0n",
        revision="revision-1",
        fields={
            "NoteKey": "\u518d\u898b\u241f\u518d\u89c1\u241fintj\u241fz\u00e0iji\u00e0n",
            "Traditional": "\u518d\u898b",
            "Simplified": "\u518d\u89c1",
            "POS": "Interjection",
            "Pinyin": "z\u00e0iji\u00e0n",
            "Definition": "goodbye",
            "DefinitionSource": "dictionary",
        },
        template_id="chinese-vocab-v1",
        profile_id="test-chinese",
    )


def _note_info(note_id: int) -> dict[str, object]:
    state = _state()
    return {
        "noteId": note_id,
        "fields": {
            name: {"value": value}
            for name, value in state.fields.items()
        },
    }


if __name__ == "__main__":
    unittest.main()
