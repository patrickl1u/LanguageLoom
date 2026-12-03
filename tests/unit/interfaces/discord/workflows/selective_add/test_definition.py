"""Focused concurrency tests for selective-add custom definitions."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from anki_builder_app.interfaces.discord.edit_sessions.models import (
    SelectiveAddRefreshInProgressError,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.definition import (
    SelectivePreviewDefinitionModal,
)
from tests.helpers.selective_add_views import (
    FakeInteraction,
    SelectiveViewContainer,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import SelectiveAddPreviewView


class SelectivePreviewDefinitionModalTests(unittest.TestCase):
    def test_intruder_submission_is_rejected_before_refresh_or_request(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        modal = SelectivePreviewDefinitionModal(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        before = sessions.get(session_id)
        interaction = FakeDiscordInteraction(user_id=999)

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add."
            "definition.apply_custom_definition_for_request"
        ) as apply_definition:
            asyncio.run(modal.on_submit(interaction))

        apply_definition.assert_not_called()
        after = sessions.get(session_id)
        self.assertIs(after.selection, before.selection)
        self.assertEqual(after.selection_revision, before.selection_revision)
        self.assertFalse(after.refreshing)
        self.assertEqual(
            interaction.response.sent_messages,
            [{"content": "Not your session.", "ephemeral": True}],
        )

    def test_refresh_claim_blocks_cancel_until_completion(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        modal = SelectivePreviewDefinitionModal(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        modal.definition_input._value = "replacement definition"
        modal.source_input._value = "custom"
        modal.pos_input._value = "Verb"
        interaction = FakeInteraction()

        def apply_while_claimed(*args, **kwargs):
            self.assertEqual(len(interaction.response.edits), 1)
            del args, kwargs
            with self.assertRaises(SelectiveAddRefreshInProgressError):
                sessions.discard(session_id)
            return preview

        with (
            patch(
                "tests.helpers.selective_add_views.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "definition.apply_custom_definition_for_request",
                side_effect=apply_while_claimed,
            ),
        ):
            asyncio.run(modal.on_submit(interaction))

        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(len(interaction.message.edits), 1)
        self.assertFalse(sessions.get(session_id).refreshing)

    def test_cancelled_submission_settles_draft_and_releases_refresh_claim(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        modal = SelectivePreviewDefinitionModal(
            session_id, sessions=sessions, container=SelectiveViewContainer(),
            context=selective_context(), preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        modal.definition_input._value = "replacement definition"
        interaction = FakeInteraction()

        async def exercise():
            started, finish = asyncio.Event(), asyncio.Event()

            async def lookup(function, *args, **kwargs):
                started.set()
                await finish.wait()
                return preview

            with patch("tests.helpers.selective_add_views.asyncio.to_thread", lookup):
                task = asyncio.create_task(modal.on_submit(interaction))
                try:
                    await asyncio.wait_for(started.wait(), timeout=1)
                    task.cancel()
                    self.assertTrue(sessions.get(session_id).refreshing)
                finally:
                    finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=1)

        asyncio.run(exercise())
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertEqual(len(interaction.message.edits), 1)


if __name__ == "__main__":
    unittest.main()
