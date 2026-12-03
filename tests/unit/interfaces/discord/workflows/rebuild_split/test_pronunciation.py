"""Focused tests for split-rebuild pronunciation selection callbacks."""

from __future__ import annotations

from tests.helpers.discord_display import ChineseDisplayFormatter

from dataclasses import replace
from typing import cast
import unittest
from unittest.mock import patch

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    SelectiveAddPreview,
    SelectiveCardState,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    RebuildRefreshInProgressError,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split import (
    pronunciation as subject,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation_port import (
    RebuildSplitNavigator,
)
from anki_builder_app.languages import PronunciationOption
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from tests.helpers.edit_card_views import _immediate_to_thread, _sample_state, _split_preview, _store_rebuild_session


FIRST_READING = "wushi"
SECOND_READING = "wu-shi"
OPTION_ID = "b0:s1"


class _RefreshWorkflow:
    def __init__(
        self,
        result: SelectiveAddPreview,
        *,
        error: Exception | None = None,
        before_return=None,
    ) -> None:
        self.result = result
        self.error = error
        self.before_return = before_return
        self.calls: list[dict[str, object]] = []

    def refresh_card_states(
        self,
        preview: SelectiveAddPreview,
        *,
        bundle_pronunciations: dict[int, str],
        sense_pronunciations: dict[str, str],
    ) -> SelectiveAddPreview:
        self.calls.append(
            {
                "preview": preview,
                "bundle_pronunciations": dict(bundle_pronunciations),
                "sense_pronunciations": dict(sense_pronunciations),
            }
        )
        if self.before_return is not None:
            self.before_return()
        if self.error is not None:
            raise self.error
        return self.result


class _RequestContainer:
    def __init__(self, workflow: _RefreshWorkflow) -> None:
        self.workflow = workflow
        self.bindings: list[dict[type, object]] = []
        self.dependencies: list[type] = []

    def __call__(self, bindings: dict[type, object]):
        self.bindings.append(dict(bindings))
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def get(self, dependency: type):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        self.dependencies.append(dependency)
        if dependency is SelectiveSensePreviewWorkflow:
            return self.workflow
        raise AssertionError(f"unexpected dependency: {dependency!r}")


class _Navigator:
    def display(self):
        from tests.helpers.discord_display import ChineseDisplayFormatter
        return ChineseDisplayFormatter("both", "zh")

    def __init__(self) -> None:
        self.view = object()
        self.view_calls = 0

    def example_selection_view(self):
        self.view_calls += 1
        return self.view


def _multi_reading_preview() -> SelectiveAddPreview:
    preview = _split_preview()
    first = preview.options[0]
    return replace(
        preview,
        options=(
            replace(
                first,
                pronunciation_options=(
                    PronunciationOption(FIRST_READING),
                    PronunciationOption(SECOND_READING),
                ),
            ),
            *preview.options[1:],
        ),
    )


def _refreshed_preview(preview: SelectiveAddPreview) -> SelectiveAddPreview:
    first = preview.options[0]
    base_note_key = first.base_note_key.replace(FIRST_READING, SECOND_READING)
    return replace(
        preview,
        options=(
            replace(
                first,
                pronunciation=SECOND_READING,
                base_note_key=base_note_key,
                note_key=f"{base_note_key}\u241fs1",
                card_state=SelectiveCardState.EXISTING_SUSPENDED,
            ),
            *preview.options[1:],
        ),
    )


def _menu_fixture(
    workflow: _RefreshWorkflow,
) -> tuple[
    subject.RebuildSensePronunciationMenu,
    RebuildSessionService,
    object,
    _RequestContainer,
    _Navigator,
]:
    preview = _multi_reading_preview()
    session_id, sessions = _store_rebuild_session(
        _sample_state(),
        preview=preview,
        schedule_summary=CardScheduleSummary(
            note_id=1,
            card_ids=(201,),
            studied=True,
        ),
        selected_option_ids=(OPTION_ID,),
        pronunciation_selections={OPTION_ID: FIRST_READING},
        preserve_option_id=OPTION_ID,
    )
    rebuild_sessions = RebuildSessionService(sessions.store)
    container = _RequestContainer(workflow)
    context = DiscordRequestContext(
        user_id=123,
        guild_id=456,
        profile_id="profile-rebuild",
    )
    navigator = _Navigator()
    menu = subject.RebuildSensePronunciationMenu(
        session_id,
        rebuild_sessions=rebuild_sessions,
        callback_scope=DiscordEditCallbackScope(
            container=container,
            context=context,
        ),
        navigator=cast(RebuildSplitNavigator, navigator),
    )
    menu._values = [SECOND_READING]
    return menu, rebuild_sessions, session_id, container, navigator


class RebuildSensePronunciationMenuTests(unittest.IsolatedAsyncioTestCase):
    async def test_display_failure_preserves_selection_and_retry_succeeds(self):
        workflow = _RefreshWorkflow(_refreshed_preview(_multi_reading_preview()))
        menu, sessions, session_id, container, navigator = _menu_fixture(workflow)
        original = sessions.get_selection(session_id).selection
        with patch.object(
            DiscordEditCallbackScope,
            "display",
            side_effect=RuntimeError("settings unavailable"),
        ):
            await menu.callback(FakeDiscordInteraction())
        self.assertEqual(sessions.get_selection(session_id).selection, original)
        self.assertEqual(workflow.calls, [])
        with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
            await menu.callback(FakeDiscordInteraction())
        self.assertEqual(len(workflow.calls), 1)
        self.assertEqual(
            sessions.get_selection(session_id).selection.pronunciation_selection_map[
                OPTION_ID
            ],
            SECOND_READING,
        )

    async def test_refreshes_target_state_through_request_di_before_redraw(
        self,
    ) -> None:
        original = _multi_reading_preview()
        refreshed = _refreshed_preview(original)
        workflow = _RefreshWorkflow(refreshed)
        menu, rebuild_sessions, session_id, container, navigator = _menu_fixture(
            workflow
        )
        before = rebuild_sessions.get_selection(session_id).selection
        interaction = FakeDiscordInteraction()
        workflow.before_return = lambda: self.assertEqual(
            len(interaction.response.edits),
            1,
        )

        with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
            await menu.callback(interaction)

        selection = rebuild_sessions.get_selection(session_id).selection
        self.assertEqual(
            selection.pronunciation_selection_map,
            {OPTION_ID: SECOND_READING},
        )
        self.assertIs(selection.preview, refreshed)
        self.assertEqual(
            selection.preview.option_by_id(OPTION_ID).card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertEqual(len(workflow.calls), 1)
        self.assertIs(workflow.calls[0]["preview"], before.preview)
        self.assertEqual(workflow.calls[0]["bundle_pronunciations"], {})
        self.assertEqual(
            workflow.calls[0]["sense_pronunciations"],
            {OPTION_ID: SECOND_READING},
        )
        self.assertEqual(
            container.dependencies,
            [SelectiveSensePreviewWorkflow],
        )
        self.assertEqual(
            container.bindings[0][DiscordRequestContext].profile_id,
            "profile-rebuild",
        )
        self.assertEqual(navigator.view_calls, 1)
        self.assertIs(interaction.message.edits[-1]["view"], navigator.view)
        self.assertIn(
            SECOND_READING,
            interaction.message.edits[-1]["embeds"][0].description,
        )

    async def test_refresh_failure_preserves_prior_selection(self) -> None:
        original = _multi_reading_preview()
        workflow = _RefreshWorkflow(
            _refreshed_preview(original),
            error=RuntimeError("Anki unavailable"),
        )
        menu, rebuild_sessions, session_id, _container, navigator = _menu_fixture(
            workflow
        )
        before = rebuild_sessions.get_selection(session_id).selection
        interaction = FakeDiscordInteraction()

        with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
            await menu.callback(interaction)

        after = rebuild_sessions.get_selection(session_id).selection
        self.assertIs(after, before)
        self.assertEqual(
            after.pronunciation_selection_map,
            {OPTION_ID: FIRST_READING},
        )
        self.assertEqual(navigator.view_calls, 1)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(len(interaction.message.edits), 1)
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": (
                        "Could not refresh the target card state: "
                        "Anki unavailable"
                    ),
                    "ephemeral": True,
                }
            ],
        )

    async def test_stale_refresh_cannot_overwrite_newer_selection(self) -> None:
        original = _multi_reading_preview()
        refreshed = _refreshed_preview(original)
        workflow = _RefreshWorkflow(refreshed)
        menu, rebuild_sessions, session_id, _container, navigator = _menu_fixture(
            workflow
        )
        newer = None

        def supersede_selection() -> None:
            nonlocal newer
            newer = rebuild_sessions.update_selection(
                session_id,
                lambda selection: selection.with_current_pronunciation(
                    FIRST_READING
                ),
            )

        workflow.before_return = supersede_selection
        interaction = FakeDiscordInteraction()

        with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
            await menu.callback(interaction)

        after = rebuild_sessions.get_selection(session_id).selection
        self.assertIs(after, newer)
        self.assertIsNot(after.preview, refreshed)
        self.assertEqual(
            after.pronunciation_selection_map,
            {OPTION_ID: FIRST_READING},
        )
        self.assertEqual(navigator.view_calls, 0)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": (
                        "This rebuild preview changed while its card state was "
                        "refreshing. Choose the pronunciation again."
                    ),
                    "ephemeral": True,
                }
            ],
        )

    async def test_refresh_claim_blocks_cancel_until_completion(self) -> None:
        original = _multi_reading_preview()
        workflow = _RefreshWorkflow(_refreshed_preview(original))
        menu, rebuild_sessions, session_id, _container, navigator = _menu_fixture(
            workflow
        )
        def cancel_while_claimed() -> None:
            with self.assertRaises(RebuildRefreshInProgressError):
                rebuild_sessions.clear_selection(session_id)

        workflow.before_return = cancel_while_claimed
        interaction = FakeDiscordInteraction()

        with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
            await menu.callback(interaction)

        selection = rebuild_sessions.get_selection(session_id).selection
        self.assertEqual(
            selection.pronunciation_selection_map,
            {OPTION_ID: SECOND_READING},
        )
        self.assertEqual(navigator.view_calls, 1)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)


if __name__ == "__main__":
    unittest.main()
