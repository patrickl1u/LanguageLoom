"""Tests for Discord edit command orchestration."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.commands.edit import (
    _handle_edit_card,
    _send_edit_response,
    handle_edit_message,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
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
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import NoteSelectView
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import (
    EditSessionServices,
    build_edit_session_services,
)


class EditCommandTests(unittest.IsolatedAsyncioTestCase):
    """Verify edit command lookup, session creation, and response construction."""

    async def test_single_note_creates_session_and_complete_edit_view(self) -> None:
        note = _note(1)
        services = build_edit_session_services(id_factory=lambda: "edit-one")
        sessions = services.core
        presenter = DiscordMessagePresenter()
        container = _Container(services, presenter)
        send = AsyncMock()

        with patch(
            "anki_builder_app.interfaces.discord.commands.edit."
            "find_edit_notes_and_callback_scope",
            return_value=([note], _scope(_Runtime(), services)),
        ), patch(
            "anki_builder_app.interfaces.discord.commands.edit.asyncio.to_thread",
            new=_immediate_to_thread,
        ):
            await _send_edit_response(
                term="term",
                user_id=123,
                send=send,
                container=container,
                request_context=_context(),
            )

        view = send.await_args.kwargs["view"]
        self.assertIsInstance(view, EditCardView)
        self.assertEqual(str(view.session_id), "edit-one")
        self.assertIs(view.state, note)
        self.assertEqual(view.user_id, 123)
        self.assertIs(view.presenter, presenter)
        self.assertEqual(len(sessions), 1)
        view.stop()

    async def test_duplicate_notes_create_id_only_selection_view(self) -> None:
        notes = [_note(1), _note(2)]
        identifiers = iter(("edit-one", "edit-two"))
        services = build_edit_session_services(
            id_factory=lambda: next(identifiers)
        )
        sessions = services.core
        presenter = DiscordMessagePresenter()
        send = AsyncMock()

        with patch(
            "anki_builder_app.interfaces.discord.commands.edit."
            "find_edit_notes_and_callback_scope",
            return_value=(notes, _scope(_Runtime(), services)),
        ), patch(
            "anki_builder_app.interfaces.discord.commands.edit.asyncio.to_thread",
            new=_immediate_to_thread,
        ):
            await _send_edit_response(
                term="term",
                user_id=123,
                send=send,
                container=_Container(services, presenter),
                request_context=_context(),
            )

        view = send.await_args.kwargs["view"]
        self.assertIsInstance(view, NoteSelectView)
        menu = view.children[0]
        self.assertEqual(
            set(menu._session_ids_by_note_id.values()),
            {"edit-one", "edit-two"},
        )
        self.assertNotIn("_notes_map", vars(menu))
        self.assertEqual(len(sessions), 2)
        view.stop()

    async def test_lookup_error_and_empty_result_do_not_create_sessions(self) -> None:
        services = build_edit_session_services()
        sessions = services.core
        container = _Container(services, DiscordMessagePresenter())
        send = AsyncMock()
        with patch(
            "anki_builder_app.interfaces.discord.commands.edit."
            "find_edit_notes_and_callback_scope",
            side_effect=RuntimeError("offline"),
        ), patch(
            "anki_builder_app.interfaces.discord.commands.edit.asyncio.to_thread",
            new=_immediate_to_thread,
        ):
            await _send_edit_response("term", 123, send, container, _context())
        send.assert_awaited_once_with("AnkiConnect error: offline")
        self.assertEqual(len(sessions), 0)

        send.reset_mock()
        with patch(
            "anki_builder_app.interfaces.discord.commands.edit."
            "find_edit_notes_and_callback_scope",
            return_value=([], _scope(_Runtime(), services)),
        ), patch(
            "anki_builder_app.interfaces.discord.commands.edit.asyncio.to_thread",
            new=_immediate_to_thread,
        ):
            await _send_edit_response("term", 123, send, container, _context())
        send.assert_awaited_once_with("No cards found for **term**.")
        self.assertEqual(len(sessions), 0)

    async def test_slash_handler_enforces_channel_and_dispatches_with_bot_container(self) -> None:
        edit_channel_id = 120000000000000004
        container = object()
        wrong_channel = _CommandInteraction(channel_id=1)
        await _handle_edit_card(
            wrong_channel,
            "term",
            container=container,
            edit_channel_id=edit_channel_id,
        )
        wrong_channel.response.send_message.assert_awaited_once_with(
            f"`/edit` only works in <#{edit_channel_id}>.",
            ephemeral=True,
        )

        interaction = _CommandInteraction(channel_id=edit_channel_id)
        with patch(
            "anki_builder_app.interfaces.discord.commands.edit._send_edit_response",
            new_callable=AsyncMock,
        ) as send_response:
            await _handle_edit_card(
                interaction,
                "term",
                container=container,
                edit_channel_id=edit_channel_id,
            )

        interaction.response.defer.assert_awaited_once_with(thinking=True)
        self.assertEqual(send_response.await_args.kwargs["term"], "term")
        self.assertEqual(send_response.await_args.kwargs["user_id"], 123)
        self.assertIs(send_response.await_args.kwargs["container"], container)
        self.assertEqual(send_response.await_args.kwargs["request_context"].guild_id, 456)

    async def test_slash_handler_allows_any_channel_when_restriction_is_unset(self) -> None:
        interaction = _CommandInteraction(channel_id=123)
        container = object()
        with patch(
            "anki_builder_app.interfaces.discord.commands.edit._send_edit_response",
            new_callable=AsyncMock,
        ) as send_response:
            await _handle_edit_card(
                interaction,
                "term",
                container=container,
                edit_channel_id=None,
            )

        interaction.response.send_message.assert_not_awaited()
        interaction.response.defer.assert_awaited_once_with(thinking=True)
        self.assertIs(send_response.await_args.kwargs["container"], container)

    async def test_message_handler_dispatches_inside_typing_context(self) -> None:
        container = object()
        message = _Message()
        with patch(
            "anki_builder_app.interfaces.discord.commands.edit._send_edit_response",
            new_callable=AsyncMock,
        ) as send_response:
            await handle_edit_message(message, "term", container=container)

        self.assertEqual(message.channel.typing_context.enter_count, 1)
        self.assertEqual(message.channel.typing_context.exit_count, 1)
        self.assertEqual(send_response.await_args.kwargs["term"], "term")
        self.assertEqual(send_response.await_args.kwargs["user_id"], 123)
        self.assertIs(send_response.await_args.kwargs["send"], message.reply)
        self.assertIs(send_response.await_args.kwargs["container"], container)


class _Container:
    def __init__(
        self,
        services: EditSessionServices,
        presenter: DiscordMessagePresenter,
    ) -> None:
        self.services = services
        self.presenter = presenter

    def get(self, dependency: type):
        if dependency is EditSessionService:
            return self.services.core
        if dependency is DiscordMessagePresenter:
            return self.presenter
        if dependency is EditCardViewFactoryService:
            return EditCardViewFactoryService(EditCardView)
        raise AssertionError(dependency)


class _Runtime:
    def __init__(self) -> None:
        self.template = ChineseVocabTemplate()

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}"


class _CommandInteraction:
    def __init__(self, *, channel_id: int) -> None:
        self.channel_id = channel_id
        self.user = SimpleNamespace(id=123)
        self.guild_id = 456
        self.guild = None
        self.channel = None
        self.response = SimpleNamespace(
            defer=AsyncMock(),
            send_message=AsyncMock(),
        )
        self.followup = SimpleNamespace(send=AsyncMock())


class _TypingContext:
    def __init__(self) -> None:
        self.enter_count = 0
        self.exit_count = 0

    async def __aenter__(self):
        self.enter_count += 1

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.exit_count += 1


class _MessageChannel:
    def __init__(self) -> None:
        self.id = 789
        self.typing_context = _TypingContext()

    def typing(self) -> _TypingContext:
        return self.typing_context


class _Message:
    def __init__(self) -> None:
        self.author = SimpleNamespace(id=123)
        self.guild = SimpleNamespace(id=456)
        self.channel = _MessageChannel()
        self.reply = AsyncMock()


def _context() -> DiscordRequestContext:
    return DiscordRequestContext(user_id=123, guild_id=456, channel_id=789)


def _scope(query: _Runtime, services: EditSessionServices):
    return callback_scope(
        {
            EditNoteQueryService: query,
            WordAudioSessionService: services.word_audio,
            SentenceAudioSessionService: services.sentence_audio,
            ExamplePickerSessionService: services.examples,
            RebuildSessionService: services.rebuild,
        }
    )


async def _immediate_to_thread(func, /, *args, **kwargs):
    return func(*args, **kwargs)


def _note(note_id: int) -> NoteEditState:
    return NoteEditState(
        note_id=note_id,
        note_key=f"note-{note_id}",
        revision="test-revision",
        fields={
            "NoteKey": f"note-{note_id}",
            "Traditional": "term",
            "Simplified": "term",
        },
        profile_id="profile",
        template_id=ChineseVocabTemplate().template_id,
        display_label="term",
    )


if __name__ == "__main__":
    unittest.main()
