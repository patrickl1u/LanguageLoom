"""Tests for session-scoped Discord add-card undo controls."""

from __future__ import annotations

from tests.helpers.discord_display import ChineseDisplayFormatter

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.models import (
    AddUndoReceipt,
    AddUndoResult,
    CreatedNoteReceipt,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    no_change_mutation,
    pending_mutation,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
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
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    AddCardsActionView,
    send_add_cards_summary_with_actions,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import NoteSelectView
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.discord_callbacks import InlineWorkExecutor
from anki_builder_app.concurrency.execution import MutationExecutor
from tests.helpers.edit_sessions import build_edit_session_services


class AddCardsActionViewTests(unittest.TestCase):
    def test_summary_adds_owner_scoped_edit_and_undo_buttons_for_new_notes(self) -> None:
        sender = AsyncSender()
        container = FakeContainer(result=_undo_result(1, 1, 2))
        context = DiscordRequestContext(user_id=123, guild_id=456)

        _run(
            send_add_cards_summary_with_actions(
                sender,
                presenter=container.presenter,
                summary=_summary(_receipt()),
                container=container,
                context=context,
            )
        )

        view = sender.calls[0]["view"]
        self.assertIsInstance(view, AddCardsActionView)
        self.assertEqual(_undo_button(view).label, "Undo New Card")
        self.assertEqual(_edit_button(view).label, "Edit New Card")
        intruder = FakeInteraction(user_id=999)
        self.assertFalse(_run(view.interaction_check(intruder)))
        self.assertEqual(
            intruder.response.messages[-1]["content"],
            "Not your add-card session.",
        )
        self.assertTrue(intruder.response.messages[-1]["ephemeral"])
        view.stop()

    def test_summary_omits_undo_button_without_receipt(self) -> None:
        sender = AsyncSender()
        container = FakeContainer(result=_undo_result(0, 0, 0))

        _run(
            send_add_cards_summary_with_actions(
                sender,
                presenter=container.presenter,
                summary=_summary(None),
                container=container,
                context=DiscordRequestContext(user_id=123),
            )
        )

        self.assertNotIn("view", sender.calls[0])

    def test_undo_button_is_single_use_and_renders_completion(self) -> None:
        container = FakeContainer(result=_undo_result(1, 1, 2))
        view = AddCardsActionView(
            container,
            DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
            _receipt(),
        )
        interaction = FakeInteraction(user_id=123)

        with patch(
            "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_undo_button(view).callback(interaction))

        button = _undo_button(view)
        self.assertTrue(button.disabled)
        self.assertEqual(button.label, "Undone")
        self.assertTrue(_edit_button(view).disabled)
        self.assertEqual(_edit_button(view).label, "Edit Unavailable")
        self.assertEqual(interaction.response.edits[0]["view"], view)
        self.assertEqual(
            interaction.message.edits[-1]["content"],
            "Add-card undo complete.\n"
            "Pre-write collection sync was not requested. No local changes were needed.",
        )
        self.assertEqual(
            interaction.message.edits[-1]["embeds"][0].title,
            "Add Cards Undone",
        )
        self.assertEqual(container.workflow.receipts, [_receipt()])
        self.assertEqual(container.policy.contexts[0].profile_id, "profile-a")
        view.stop()

    def test_failed_undo_reenables_button_for_retry(self) -> None:
        container = FakeContainer(error=RuntimeError("queue changed"))
        view = AddCardsActionView(
            container,
            DiscordRequestContext(user_id=123),
            _receipt(),
        )
        interaction = FakeInteraction(user_id=123)

        with patch(
            "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_undo_button(view).callback(interaction))

        button = _undo_button(view)
        self.assertFalse(button.disabled)
        self.assertEqual(button.label, "Undo New Card")
        self.assertFalse(_edit_button(view).disabled)
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Undo failed: queue changed",
        )
        self.assertTrue(interaction.followup.messages[-1]["ephemeral"])
        view.stop()

    def test_committed_undo_with_pending_sync_is_terminal_success(self) -> None:
        result = AddUndoResult(
            deleted_note_count=1,
            deleted_card_count=1,
            restored_due_count=2,
            mutation=pending_mutation(
                MutationIdentity("pending-undo"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )
        container = FakeContainer(result=result)
        view = AddCardsActionView(
            container,
            DiscordRequestContext(user_id=123),
            _receipt(),
        )
        interaction = FakeInteraction(user_id=123)

        with patch(
            "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_undo_button(view).callback(interaction))

        self.assertTrue(view._undone)
        self.assertEqual(_undo_button(view).label, "Undone")
        content = interaction.message.edits[-1]["content"]
        self.assertIn("Add-card undo complete", content)
        self.assertIn("Saved locally", content)
        self.assertNotIn("Undo failed", content)
        view.stop()

    def test_duplicate_click_is_rejected_while_running(self) -> None:
        view = AddCardsActionView(
            FakeContainer(result=_undo_result(1, 1, 0)),
            DiscordRequestContext(user_id=123),
            _receipt(),
        )
        view._undo_in_progress = True
        interaction = FakeInteraction(user_id=123)

        _run(_undo_button(view).callback(interaction))

        self.assertEqual(
            interaction.response.messages[-1]["content"],
            "Undo is already in progress.",
        )
        self.assertTrue(interaction.response.messages[-1]["ephemeral"])
        view.stop()

    def test_timeout_disables_visible_control(self) -> None:
        view = AddCardsActionView(
            FakeContainer(result=_undo_result(1, 1, 0)),
            DiscordRequestContext(user_id=123),
            _receipt(),
        )
        message = FakeMessage()
        view.message = message

        _run(view.on_timeout())

        self.assertTrue(_undo_button(view).disabled)
        self.assertEqual(_undo_button(view).label, "Undo Expired")
        self.assertTrue(_edit_button(view).disabled)
        self.assertEqual(_edit_button(view).label, "Edit Expired")
        self.assertEqual(message.edits[-1]["view"], view)
        view.stop()

    def test_edit_button_opens_single_exact_note_directly(self) -> None:
        container = FakeContainer(result=_undo_result(1, 1, 0))
        view = AddCardsActionView(
            container,
            DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
            _receipt(),
        )
        interaction = FakeInteraction(user_id=123)
        state = _edit_state(100, "new")

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo."
                "find_edit_notes_by_ids_and_callback_scope",
                return_value=([state], container.callback_scope()),
            ) as finder,
        ):
            _run(_edit_button(view).callback(interaction))

        self.assertEqual(finder.call_args.args[2], (100,))
        self.assertEqual(interaction.followup.messages[-1]["content"], "Edit card: new")
        self.assertIsInstance(interaction.followup.messages[-1]["view"], EditCardView)
        self.assertEqual(_edit_button(view).label, "Editor Opened")
        self.assertTrue(_edit_button(view).disabled)
        self.assertFalse(_undo_button(view).disabled)
        self.assertEqual(len(container.sessions), 1)
        view.stop()

    def test_edit_button_offers_selector_for_multiple_new_sense_cards(self) -> None:
        container = FakeContainer(result=_undo_result(2, 2, 0))
        receipt = _receipt(count=2)
        view = AddCardsActionView(
            container,
            DiscordRequestContext(user_id=123, guild_id=456, channel_id=789),
            receipt,
        )
        interaction = FakeInteraction(user_id=123)
        states = [_edit_state(100, "sense 1"), _edit_state(101, "sense 2")]

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo."
                "find_edit_notes_by_ids_and_callback_scope",
                return_value=(states, container.callback_scope()),
            ) as finder,
        ):
            _run(_edit_button(view).callback(interaction))

        self.assertEqual(finder.call_args.args[2], (100, 101))
        selection_view = interaction.followup.messages[-1]["view"]
        self.assertIsInstance(selection_view, NoteSelectView)
        menu = selection_view.children[0]
        self.assertEqual([option.value for option in menu.options], ["100", "101"])
        self.assertEqual(_edit_button(view).label, "Editor Opened")
        self.assertEqual(len(container.sessions), 2)
        view.stop()

    def test_failed_edit_lookup_reenables_both_actions(self) -> None:
        view = AddCardsActionView(
            FakeContainer(result=_undo_result(1, 1, 0)),
            DiscordRequestContext(user_id=123),
            _receipt(),
        )
        interaction = FakeInteraction(user_id=123)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.add_card_undo."
                "find_edit_notes_by_ids_and_callback_scope",
                side_effect=RuntimeError("Anki is unavailable"),
            ),
        ):
            _run(_edit_button(view).callback(interaction))

        self.assertFalse(_edit_button(view).disabled)
        self.assertEqual(_edit_button(view).label, "Edit New Card")
        self.assertFalse(_undo_button(view).disabled)
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Open editor failed: Anki is unavailable",
        )
        self.assertTrue(interaction.followup.messages[-1]["ephemeral"])
        view.stop()

    def test_edit_and_undo_reject_each_other_while_opening(self) -> None:
        view = AddCardsActionView(
            FakeContainer(result=_undo_result(1, 1, 0)),
            DiscordRequestContext(user_id=123),
            _receipt(),
        )

        view._edit_in_progress = True
        undo_interaction = FakeInteraction(user_id=123)
        _run(_undo_button(view).callback(undo_interaction))
        self.assertEqual(
            undo_interaction.response.messages[-1]["content"],
            "The card editor is opening.",
        )

        view._edit_in_progress = False
        view._undo_in_progress = True
        edit_interaction = FakeInteraction(user_id=123)
        _run(_edit_button(view).callback(edit_interaction))
        self.assertEqual(
            edit_interaction.response.messages[-1]["content"],
            "Undo is already in progress.",
        )
        view.stop()

    def test_edit_rejects_terminal_and_duplicate_editor_states(self) -> None:
        cases = (
            ("_undone", "This add has already been undone."),
            ("_edit_opened", "The card editor is already open."),
            ("_edit_in_progress", "The card editor is already opening."),
        )

        for state_name, expected_message in cases:
            with self.subTest(state=state_name):
                view = AddCardsActionView(
                    FakeContainer(result=_undo_result(1, 1, 0)),
                    DiscordRequestContext(user_id=123),
                    _receipt(),
                )
                setattr(view, state_name, True)
                interaction = FakeInteraction(user_id=123)

                _run(_edit_button(view).callback(interaction))

                self.assertEqual(
                    interaction.response.messages[-1]["content"],
                    expected_message,
                )
                self.assertTrue(
                    interaction.response.messages[-1]["ephemeral"],
                )
                view.stop()


def _receipt(*, count: int = 1) -> AddUndoReceipt:
    return AddUndoReceipt(
        profile_id="profile-a",
        created_notes=tuple(
            CreatedNoteReceipt(
                note_id=100 + index,
                card_ids=(1000 + index,),
                label="new" if count == 1 else f"sense {index + 1}",
                revision=f"revision-{index}",
            )
            for index in range(count)
        ),
    )


def _undo_result(
    deleted_notes: int,
    deleted_cards: int,
    restored_due: int,
) -> AddUndoResult:
    return AddUndoResult(
        deleted_note_count=deleted_notes,
        deleted_card_count=deleted_cards,
        restored_due_count=restored_due,
        mutation=no_change_mutation(MutationIdentity("undo-result-test")),
    )


def _summary(receipt: AddUndoReceipt | None) -> UpsertSummary:
    return UpsertSummary(
        parsed_terms=["new"],
        total_candidates=1,
        added=1,
        updated=0,
        rejected=0,
        candidates=[],
        messages=["added new"],
        positioning_results=[],
        mutation=no_change_mutation(MutationIdentity("undo-test")),
        undo_receipt=receipt,
    )


def _undo_button(view: AddCardsActionView) -> discord.ui.Button:
    return view.undo_add


def _edit_button(view: AddCardsActionView) -> discord.ui.Button:
    return view.edit_cards


def _edit_state(note_id: int, label: str) -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=note_id,
        note_key=f"key-{note_id}",
        revision="test-revision",
        fields={
            "NoteKey": f"key-{note_id}",
            "Traditional": label,
            "Simplified": label,
        },
        profile_id="profile-a",
        template_id=template.template_id,
        display_label=label,
    )


def _run(awaitable):
    return asyncio.run(awaitable)


async def _immediate_to_thread(func, *args, **kwargs):
    return func(*args, **kwargs)


class FakeContainer:
    def __init__(
        self,
        *,
        result: AddUndoResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.presenter = DiscordMessagePresenter()
        self.workflow = FakeUndoWorkflow(result=result, error=error)
        self.policy = FakeWritePolicy()
        self.profile = SimpleNamespace(profile_id="profile-a")
        self.session_services = build_edit_session_services()
        self.sessions = self.session_services.core

    def __call__(self, values):
        return FakeRequestContainer(self)

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is MutationExecutor:
            return InlineWorkExecutor()
        if dependency.__name__ == "DiscordMessagePresenter":
            return self.presenter
        if dependency is EditSessionService:
            return self.sessions
        if dependency is EditCardViewFactoryService:
            return EditCardViewFactoryService(EditCardView)
        raise KeyError(dependency)

    def callback_scope(self):
        return callback_scope(
            {
                EditNoteQueryService: FakeEditNoteQuery(),
                WordAudioSessionService: self.session_services.word_audio,
                SentenceAudioSessionService: self.session_services.sentence_audio,
                ExamplePickerSessionService: self.session_services.examples,
                RebuildSessionService: self.session_services.rebuild,
            }
        )


class FakeRequestContainer:
    def __init__(self, parent: FakeContainer) -> None:
        self.parent = parent

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        name = dependency.__name__
        if name == "AnkiAccessPolicy":
            return self.parent.policy
        if name == "StudyProfile":
            return self.parent.profile
        if name == "AddCardUndoWorkflow":
            return self.parent.workflow
        raise KeyError(dependency)


class FakeUndoWorkflow:
    def __init__(
        self,
        *,
        result: AddUndoResult | None,
        error: Exception | None,
    ) -> None:
        self.result = result
        self.error = error
        self.receipts: list[AddUndoReceipt] = []

    def undo(self, receipt: AddUndoReceipt) -> AddUndoResult:
        self.receipts.append(receipt)
        if self.error is not None:
            raise self.error
        if self.result is None:
            raise AssertionError("missing undo result")
        return self.result


class FakeWritePolicy:
    def __init__(self) -> None:
        self.contexts: list[DiscordRequestContext] = []

    def ensure_can_write(self, *, context, profile) -> None:
        self.contexts.append(context)


class FakeEditNoteQuery:
    def __init__(self) -> None:
        self.card_template = ChineseVocabTemplate()

    def card_template_for_state(self, state: NoteEditState):
        return self.card_template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"Rendered {state.display_label}"


class FakeInteraction:
    def __init__(self, *, user_id: int) -> None:
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = 456
        self.channel_id = 789
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.message = FakeMessage()


class FakeResponse:
    def __init__(self) -> None:
        self.edits: list[dict] = []
        self.messages: list[dict] = []

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(
        self,
        content: str,
        *,
        ephemeral: bool = False,
        **kwargs,
    ) -> None:
        self.messages.append({"content": content, "ephemeral": ephemeral, **kwargs})


class FakeFollowup:
    def __init__(self) -> None:
        self.messages: list[dict] = []

    async def send(self, content=None, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


class FakeMessage:
    def __init__(self) -> None:
        self.edits: list[dict] = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)


class AsyncSender:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, content=None, **kwargs):
        self.calls.append({"content": content, **kwargs})
        return SimpleNamespace()
