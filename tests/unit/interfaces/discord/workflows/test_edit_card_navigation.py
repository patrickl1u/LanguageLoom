"""Tests for explicit Discord edit-card navigation."""

from __future__ import annotations

import unittest

import discord

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    refresh_edit_card_message,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    def __init__(self) -> None:
        self.template = ChineseVocabTemplate()

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}"


class _ViewFactory:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(
            {
                "session_id": session_id,
                "sessions": sessions,
                "callback_scope": callback_scope,
                "presenter": presenter,
            }
        )
        view = discord.ui.View()
        view.session_id = session_id
        return view


class EditCardNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_resolves_current_state_and_uses_explicit_factory(self) -> None:
        services = build_edit_session_services(id_factory=lambda: "session")
        sessions = services.core
        state = _state()
        session_id = sessions.create(state, user_id=123, guild_id=456)
        runtime = _Runtime()
        scope = callback_scope({EditNoteQueryService: runtime})
        presenter = DiscordMessagePresenter()
        view_factory = _ViewFactory()
        edits: list[dict[str, object]] = []

        async def edit_message(**kwargs) -> None:
            edits.append(kwargs)

        await refresh_edit_card_message(
            edit_message,
            session_id,
            sessions,
            callback_scope=scope,
            presenter=presenter,
            view_factory=view_factory,
        )

        self.assertEqual(edits[0]["content"], "Edit card: trad")
        self.assertEqual(edits[0]["view"].session_id, session_id)
        self.assertEqual(
            view_factory.calls,
            [
                {
                    "session_id": session_id,
                    "sessions": sessions,
                    "callback_scope": scope,
                    "presenter": presenter,
                }
            ],
        )
        edits[0]["view"].stop()


def _state() -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=1,
        note_key="key",
        revision="test-revision",
        fields={
            "Traditional": "trad",
            "Simplified": "simp",
            "POS": "Verb",
            "Pinyin": "reading",
        },
        template_id=template.template_id,
    )


if __name__ == "__main__":
    unittest.main()
