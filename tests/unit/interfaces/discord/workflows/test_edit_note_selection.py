"""Tests for Discord duplicate-note selection presentation."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import (
    NoteSelectMenu,
    NoteSelectView,
    send_edit_notes_response,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import (
    EditSessionServices,
    build_edit_session_services,
)


class _Runtime:
    def __init__(self, events: list[str] | None = None) -> None:
        self.card_template = ChineseVocabTemplate()
        self.events = events

    def card_template_for_state(self, state: NoteEditState):
        if self.events is not None:
            self.events.append("query")
        return self.card_template

    def format_edit_card(self, state: NoteEditState) -> str:
        if self.events is not None:
            self.events.append("query")
        return f"rendered:{state.note_id}"


class _Response:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.defers = 0
        self.messages: list[dict[str, object]] = []

    async def defer(self) -> None:
        self.defers += 1
        self.events.append("defer")

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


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


class EditNoteSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_response_opens_one_exact_note_directly(self) -> None:
        state = _state(note_id=10, note_key="key", definition="definition")
        services = build_edit_session_services(id_factory=lambda: "session")
        sessions = services.core
        runtime = _Runtime()
        scope = _callback_scope(runtime, services)
        presenter = DiscordMessagePresenter()
        send = AsyncMock()

        await send_edit_notes_response(
            send,
            notes=[state],
            selection_term="this add",
            user_id=123,
            guild_id=456,
            sessions=sessions,
            callback_scope=scope,
            presenter=presenter,
            view_factory=EditCardView,
        )

        self.assertEqual(send.await_args.args[0], "Edit card: trad")
        view = send.await_args.kwargs["view"]
        self.assertIsInstance(view, EditCardView)
        self.assertEqual(view.session_id, "session")
        self.assertIs(view.state, state)
        self.assertEqual(len(sessions), 1)
        view.stop()

    async def test_send_response_offers_selector_for_multiple_exact_notes(self) -> None:
        states = [
            _state(note_id=10, note_key="key-10", definition="first"),
            _state(note_id=11, note_key="key-11", definition="second"),
        ]
        identifiers = iter(("session-10", "session-11"))
        services = build_edit_session_services(
            id_factory=lambda: next(identifiers)
        )
        sessions = services.core
        send = AsyncMock()

        await send_edit_notes_response(
            send,
            notes=states,
            selection_term="this add",
            user_id=123,
            guild_id=456,
            sessions=sessions,
            callback_scope=_callback_scope(_Runtime(), services),
            presenter=DiscordMessagePresenter(),
            view_factory=EditCardView,
        )

        self.assertEqual(
            send.await_args.args[0],
            "Found 2 cards for this add. Choose one from the selector.",
        )
        view = send.await_args.kwargs["view"]
        self.assertIsInstance(view, NoteSelectView)
        menu = view.children[0]
        self.assertEqual([option.value for option in menu.options], ["10", "11"])
        self.assertEqual(len(sessions), 2)
        view.stop()

    async def test_send_response_rejects_empty_note_list(self) -> None:
        with self.assertRaisesRegex(ValueError, "without an editable note"):
            await send_edit_notes_response(
                AsyncMock(),
                notes=[],
                selection_term="this add",
                user_id=123,
                guild_id=456,
                sessions=build_edit_session_services().core,
                callback_scope=callback_scope(
                    {EditNoteQueryService: _Runtime()}
                ),
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )

    async def test_menu_resolves_current_session_and_rejects_other_users(self) -> None:
        state = _state(note_id=10, note_key="key", definition="definition")
        services = build_edit_session_services(id_factory=lambda: "session")
        sessions = services.core
        session_id = sessions.create(state, user_id=123, guild_id=456)
        events: list[str] = []
        runtime = _Runtime(events)
        scope = _callback_scope(runtime, services)
        presenter = DiscordMessagePresenter()
        view = NoteSelectView(
            (session_id,),
            sessions,
            callback_scope=scope,
            presenter=presenter,
            view_factory=EditCardView,
        )
        menu = view.children[0]

        self.assertIsInstance(menu, NoteSelectMenu)
        self.assertFalse(hasattr(menu, "parent_view"))
        menu._values = ["10"]
        events.clear()

        wrong_user = _Interaction(user_id=999)
        await menu.callback(wrong_user)
        self.assertEqual(wrong_user.response.messages[0]["content"], "Not your session.")

        owner = _Interaction(user_id=123, events=events)
        await menu.callback(owner)
        self.assertEqual(owner.response.defers, 1)
        self.assertEqual(events[0], "defer")
        self.assertEqual(owner.edits[0]["content"], "Edit card: trad")
        self.assertEqual(owner.edits[0]["view"].session_id, session_id)
        view.stop()
        owner.edits[0]["view"].stop()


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


def _callback_scope(
    query: _Runtime,
    services: EditSessionServices,
):
    return callback_scope(
        {
            EditNoteQueryService: query,
            WordAudioSessionService: services.word_audio,
            SentenceAudioSessionService: services.sentence_audio,
            ExamplePickerSessionService: services.examples,
            RebuildSessionService: services.rebuild,
        }
    )


if __name__ == "__main__":
    unittest.main()
