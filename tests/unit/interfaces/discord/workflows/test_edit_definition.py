"""Tests for existing-card definition Discord controls."""

from __future__ import annotations

from types import SimpleNamespace
import asyncio
import unittest
from unittest.mock import patch

import discord

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.edit_definition import (
    definition_update_fields,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationCommitState,
    MutationResult,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_definition import (
    DefinitionUpdatePreviewView,
    EditDefinitionModal,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    def __init__(self) -> None:
        self.template = ChineseVocabTemplate()
        self.saved: list[dict[str, str]] = []
        self.save_error: Exception | None = None
        self.sync_state = PostWriteSyncState.SYNCHRONIZED

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}"

    def save(
        self,
        state: NoteEditState,
        override: DefinitionOverride,
        *,
        mutation_identity,
    ) -> EditMutationResult:
        if self.save_error is not None:
            raise self.save_error
        fields = definition_update_fields(self.template, override)
        state.fields.update(fields)
        self.saved.append(fields)
        return _edit_result(fields, mutation_identity, self.sync_state)


class _Message:
    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)


class _Response:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []
        self.modals: list[discord.ui.Modal] = []
        self.deferred = False

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_modal(self, modal: discord.ui.Modal) -> None:
        self.modals.append(modal)

    async def defer(self, **kwargs) -> None:
        self.deferred = True


class _Followup:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    async def send(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


class _Interaction:
    def __init__(self, user_id: int, *, guild_id: int | None = 456) -> None:
        self.id = 1001
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.response = _Response()
        self.followup = _Followup()


class _ViewFactory:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(session_id)
        if self.error is not None:
            raise self.error
        view = discord.ui.View()
        view.session_id = session_id
        return view


class EditDefinitionControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.to_thread = patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            _immediate_to_thread,
        )
        self.to_thread.start()
        self.addCleanup(self.to_thread.stop)

    async def test_save_feedback_precedes_write_and_rapid_click_is_private(self):
        from anki_builder_app.concurrency.execution import MutationExecutor
        from tests.helpers.example_translations import HeldExecutor
        sid, sessions, state = _session()
        runtime = _Runtime()
        view = _preview(sid, sessions, runtime, _Message(), _ViewFactory())
        held = HeldExecutor()
        view.callback_scope.container.dependencies[MutationExecutor] = held
        first = _Interaction(123)
        work = asyncio.create_task(view.save.callback(first))
        try:
            await held.started.wait()
            working = first.response.edits[-1]["view"]
            self.assertEqual(working.children[0].label, "Saving definition…")
            self.assertTrue(working.children[0].disabled)
            duplicate = _Interaction(123)
            await view.save.callback(duplicate)
            self.assertTrue(duplicate.response.messages[-1]["ephemeral"])
            self.assertEqual(len(held.users), 1)
        finally:
            held.release.set()
            await work
        self.assertTrue(view.is_finished())
        self.assertEqual(len(runtime.saved), 1)

    async def test_legacy_edit_cards_import_path_is_not_preserved(self) -> None:
        self.assertFalse(hasattr(edit_cards, "EditDefinitionModal"))
        self.assertFalse(hasattr(edit_cards, "DefinitionUpdatePreviewView"))

    async def test_modal_rejects_empty_and_sends_normalized_preview(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime()
        factory = _ViewFactory()
        modal = EditDefinitionModal(
            session_id,
            _Message(),
            sessions=sessions,
            callback_scope=_scope(runtime),
            presenter=DiscordMessagePresenter(),
            view_factory=factory,
            default_definition="old definition",
            default_source="",
        )
        self.assertFalse(hasattr(modal, "pos_input"))
        self.assertEqual(modal.title, "Custom Definition")
        self.assertIsNone(modal.source_input.default)

        _set_text(modal.definition_input, "   ")
        empty = _Interaction(user_id=123)
        await modal.on_submit(empty)
        self.assertEqual(empty.response.messages[0]["content"], "Definition cannot be empty.")

        _set_text(modal.definition_input, "  manual   definition  ")
        _set_text(modal.source_input, "")
        submitted = _Interaction(user_id=123)
        await modal.on_submit(submitted)

        message = submitted.response.messages[0]
        self.assertEqual(message["content"], "Review definition update.")
        preview = message["view"]
        self.assertIsInstance(preview, DefinitionUpdatePreviewView)
        self.assertEqual(preview.override, DefinitionOverride("manual definition"))
        preview.stop()

    async def test_modal_edit_delivery_replaces_the_current_preview(self) -> None:
        session_id, sessions, _state = _session()
        modal = EditDefinitionModal(
            session_id,
            _Message(),
            sessions=sessions,
            callback_scope=_scope(_Runtime()),
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
            delivery="edit",
        )
        _set_text(modal.definition_input, "replacement")
        interaction = _Interaction(user_id=123)

        await modal.on_submit(interaction)

        self.assertEqual(interaction.response.edits[0]["content"], "Review definition update.")
        interaction.response.edits[0]["view"].stop()

    async def test_preview_save_persists_fields_and_refreshes_through_factory(self) -> None:
        session_id, sessions, state = _session()
        runtime = _Runtime()
        message = _Message()
        factory = _ViewFactory()
        view = _preview(session_id, sessions, runtime, message, factory)

        await _button(view, "Save").callback(_Interaction(user_id=123))

        self.assertEqual(
            runtime.saved,
            [
                {
                    "Definition": "1. manual &lt;definition&gt;",
                    "DefinitionSource": "custom",
                    "DefinitionFlag": "",
                }
            ],
        )
        self.assertEqual(state.fields["Definition"], "1. manual &lt;definition&gt;")
        self.assertEqual(message.edits[0]["content"], "Edit card: trad")
        self.assertEqual(factory.calls, [session_id])
        self.assertTrue(all(child.disabled for child in view.children))
        message.edits[0]["view"].stop()

    async def test_preview_save_rejects_other_users_and_reports_write_failures(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime()
        runtime.save_error = RuntimeError("write failed")
        view = _preview(session_id, sessions, runtime, _Message(), _ViewFactory())

        wrong_user = _Interaction(user_id=999)
        await _button(view, "Save").callback(wrong_user)
        self.assertEqual(wrong_user.response.messages[0]["content"], "Not your session.")

        owner = _Interaction(user_id=123)
        await _button(view, "Save").callback(owner)
        self.assertEqual(owner.followup.messages[0]["content"], "The card operation could not finish. Review the current result before retrying.")
        view.stop()

    async def test_refresh_failure_does_not_turn_a_saved_definition_into_an_error(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime()
        view = _preview(
            session_id,
            sessions,
            runtime,
            _Message(),
            _ViewFactory(error=RuntimeError("message gone")),
        )
        interaction = _Interaction(user_id=123)

        await _button(view, "Save").callback(interaction)

        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Definition updated.\n"
            "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
        )
        self.assertEqual(len(runtime.saved), 1)

    async def test_sync_failure_reports_committed_definition_without_retry_failure(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime()
        runtime.sync_state = PostWriteSyncState.PENDING
        view = _preview(session_id, sessions, runtime, _Message(), _ViewFactory())
        interaction = _Interaction(user_id=123)

        await _button(view, "Save").callback(interaction)

        content = interaction.followup.messages[-1]["content"]
        self.assertIn("Definition updated.", content)
        self.assertIn("Saved locally", content)
        self.assertNotIn("Anki update failed", content)
        self.assertEqual(len(runtime.saved), 1)

    async def test_custom_definition_and_discard_controls_enforce_session_owner(self) -> None:
        session_id, sessions, _state = _session()
        view = _preview(session_id, sessions, _Runtime(), _Message(), _ViewFactory())

        wrong_custom = _Interaction(user_id=999)
        await _button(view, "Use Custom Definition").callback(wrong_custom)
        self.assertEqual(wrong_custom.response.messages[0]["content"], "Not your session.")

        owner_custom = _Interaction(user_id=123)
        await _button(view, "Use Custom Definition").callback(owner_custom)
        modal = owner_custom.response.modals[0]
        self.assertIsInstance(modal, EditDefinitionModal)
        self.assertEqual(modal.delivery, "edit")
        self.assertEqual(modal.definition_input.default, "manual <definition>")

        wrong_discard = _Interaction(user_id=999)
        await _button(view, "Discard").callback(wrong_discard)
        self.assertEqual(wrong_discard.response.messages[0]["content"], "Not your session.")

        owner_discard = _Interaction(user_id=123)
        await _button(view, "Discard").callback(owner_discard)
        self.assertEqual(owner_discard.response.edits[0]["content"], "Discarded.")
        self.assertTrue(all(child.disabled for child in view.children))


def _session() -> tuple[str, EditSessionService, NoteEditState]:
    template = ChineseVocabTemplate()
    state = NoteEditState(
        note_id=1,
        note_key="key",
        revision="test-revision",
        fields={
            "Traditional": "trad",
            "Definition": "old definition",
            "DefinitionSource": "dictionary",
        },
        template_id=template.template_id,
    )
    sessions = build_edit_session_services(
        id_factory=lambda: "session"
    ).core
    return sessions.create(state, user_id=123, guild_id=456), sessions, state


def _preview(session_id, sessions, runtime, message, factory):
    return DefinitionUpdatePreviewView(
        session_id,
        DefinitionOverride("manual <definition>", source="custom"),
        message,
        sessions=sessions,
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=factory,
    )


def _scope(runtime: _Runtime):
    return callback_scope(
        {
            EditNoteQueryService: runtime,
            EditDefinitionService: runtime,
        }
    )


def _button(view: discord.ui.View, label: str):
    return next(child for child in view.children if getattr(child, "label", None) == label)


def _set_text(text_input: discord.ui.TextInput, value: str) -> None:
    text_input._value = value


def _edit_result(fields, identity, sync_state) -> EditMutationResult:
    return EditMutationResult(
        fields=dict(fields),
        mutation=MutationResult(
            identity=identity,
            commit_state=MutationCommitState.COMMITTED,
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            sync=PostWriteSyncOutcome(sync_state),
        ),
    )


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


if __name__ == "__main__":
    unittest.main()
