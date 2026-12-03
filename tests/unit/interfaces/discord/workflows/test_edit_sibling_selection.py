"""Tests for strict split-sibling Discord selection."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

import discord

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_sibling_selection import (
    SplitSiblingSelectMenu,
    SplitSiblingSelectView,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    def __init__(self, events: list[str] | None = None) -> None:
        self.template = ChineseVocabTemplate()
        self.events = events

    def card_template_for_state(self, state: NoteEditState):
        if self.events is not None:
            self.events.append("query")
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        if self.events is not None:
            self.events.append("query")
        return f"rendered:{state.note_id}"


class _Response:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.defers = 0
        self.messages: list[dict[str, object]] = []

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def defer(self) -> None:
        self.defers += 1
        self.events.append("defer")


class _Interaction:
    def __init__(
        self,
        user_id: int,
        events: list[str] | None = None,
        *,
        guild_id: int | None = 456,
    ) -> None:
        self.events = events if events is not None else []
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.response = _Response(self.events)
        self.edits: list[dict[str, object]] = []

    async def edit_original_response(self, **kwargs) -> None:
        self.events.append("edit")
        self.edits.append(kwargs)


class _ViewFactory:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(session_id)
        view = discord.ui.View()
        view.session_id = session_id
        return view


class EditSiblingSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_edit_cards_import_path_is_not_preserved(self) -> None:
        self.assertFalse(hasattr(edit_cards, "SplitSiblingSelectMenu"))
        self.assertFalse(hasattr(edit_cards, "SplitSiblingSelectView"))

    async def test_view_projects_metadata_and_navigates_through_explicit_factory(self) -> None:
        services = build_edit_session_services(
            id_factory=_ids("first", "second")
        )
        sessions = services.core
        first_id = sessions.create(
            _state(note_id=1, source="corpus", flag="reviewed"),
            user_id=123,
            guild_id=456,
        )
        second_id = sessions.create(
            _state(note_id=2, definition="x" * 120),
            user_id=123,
            guild_id=456,
        )
        factory = _ViewFactory()
        events: list[str] = []
        scope = callback_scope({EditNoteQueryService: _Runtime(events)})
        view = SplitSiblingSelectView(
            (first_id, second_id),
            sessions,
            callback_scope=scope,
            presenter=DiscordMessagePresenter(),
            view_factory=factory,
        )
        menu = view.children[0]

        self.assertIsInstance(menu, SplitSiblingSelectMenu)
        self.assertFalse(hasattr(menu, "parent_view"))
        self.assertEqual(menu.options[0].description, "corpus / reviewed")
        self.assertEqual(menu.options[1].description, "x" * 97 + "...")

        menu._values = ["2"]
        events.clear()
        wrong_user = _Interaction(user_id=999)
        await menu.callback(wrong_user)
        self.assertEqual(wrong_user.response.messages[0]["content"], "Not your session.")

        owner = _Interaction(user_id=123, events=events)
        await menu.callback(owner)
        self.assertEqual(owner.response.defers, 1)
        self.assertEqual(events[0], "defer")
        self.assertEqual(owner.edits[0]["content"], "Edit card: trad")
        self.assertEqual(owner.edits[0]["view"].session_id, second_id)
        self.assertEqual(factory.calls, [second_id])
        owner.edits[0]["view"].stop()
        view.stop()


def _state(
    *,
    note_id: int,
    source: str = "",
    flag: str = "",
    definition: str = "definition",
) -> NoteEditState:
    template = ChineseVocabTemplate()
    key = f"trad\u241fsimp\u241fverb\u241freading\u241fs{note_id}"
    return NoteEditState(
        note_id=note_id,
        note_key=key,
        revision="test-revision",
        fields={
            "NoteKey": key,
            "Traditional": "trad",
            "Simplified": "simp",
            "POS": "Verb",
            "Pinyin": "reading",
            "Definition": definition,
            "ExampleSource": source,
            "ExampleFlag": flag,
        },
        template_id=template.template_id,
    )


def _ids(*values: str):
    remaining = iter(values)
    return lambda: next(remaining)


if __name__ == "__main__":
    unittest.main()
