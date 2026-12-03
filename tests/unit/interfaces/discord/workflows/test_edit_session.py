"""Tests for repository-backed Discord edit session access."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    EditSessionBound,
    RebuildSessionBound,
)
from tests.helpers.edit_sessions import build_edit_session_services


class _Bound(EditSessionBound):
    def __init__(self, session_id, sessions) -> None:
        self._bind_edit_session(session_id, sessions)


class _RebuildBound(RebuildSessionBound):
    def __init__(self, session_id, sessions, rebuild_sessions) -> None:
        self._bind_rebuild_session(session_id, sessions, rebuild_sessions)


class EditSessionBoundTests(unittest.TestCase):
    def test_edit_properties_resolve_the_current_repository_record(self) -> None:
        services = build_edit_session_services(id_factory=lambda: "session")
        sessions = services.core
        state = _state()
        session_id = sessions.create(state, user_id=123, guild_id=456)

        bound = _Bound(session_id, sessions)

        self.assertEqual(bound.session_id, session_id)
        self.assertIs(bound.sessions, sessions)
        self.assertIs(bound.state, state)
        self.assertEqual(bound.user_id, 123)
        self.assertEqual(bound.guild_id, 456)

    def test_rebuild_properties_and_transition_use_the_attached_aggregate(self) -> None:
        services = build_edit_session_services(id_factory=lambda: "session")
        sessions = services.core
        session_id = sessions.create(_state(), user_id=123, guild_id=None)
        selection = SelectiveSenseSelection(_preview("first"))
        services.rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                word="term",
                schedule_summary=CardScheduleSummary(
                    note_id=1,
                    card_ids=(10,),
                    studied=True,
                ),
                selection=selection,
            ),
        )
        bound = _RebuildBound(session_id, sessions, services.rebuild)

        self.assertEqual(bound.word, "term")
        self.assertEqual(bound.preview.term, "first")
        self.assertTrue(bound.schedule_summary.studied)
        replacement = SelectiveSenseSelection(_preview("replacement"))

        updated = bound.update_rebuild_selection(lambda _current: replacement)

        self.assertIs(updated, replacement)
        self.assertIs(bound.rebuild_selection, replacement)


def _state() -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=1,
        note_key="key",
        revision="test-revision",
        fields={"Traditional": "trad"},
        template_id=template.template_id,
    )


def _preview(term: str) -> SelectiveAddPreview:
    return SelectiveAddPreview(
        raw_term=term,
        term=term,
        primary=term,
        secondary="",
        matched_term=term,
        entries=(),
        seed_definitions=(),
        seed_pronunciation="",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=(),
    )


if __name__ == "__main__":
    unittest.main()
