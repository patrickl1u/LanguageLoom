"""Focused tests for unsplit pronunciation selection callbacks."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateSnapshot,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    SelectiveAddRefreshInProgressError,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation import (
    BundlePronunciationMenu,
)
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    FIRST_READING,
    SECOND_READING,
    FakeInteraction,
    SelectiveViewContainer,
    buttons_by_label,
    card_entry,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)


class BundlePronunciationMenuTests(unittest.TestCase):
    """A reading change must recapture state before redrawing the preview."""

    def test_display_failure_leaves_refresh_available_for_retry(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        menu = BundlePronunciationMenu(
            session_id,
            0,
            row=1,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation.display_for_request",
            side_effect=RuntimeError("settings unavailable"),
        ):
            asyncio.run(menu.callback(interaction))
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertEqual(
            sessions.get(session_id).selection.bundle_pronunciation_map, {}
        )
        self.assertIn("Please try again", interaction.response.messages[-1]["content"])
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation.prepare_card_state_targets_for_request",
            return_value=preview,
        ):
            asyncio.run(menu.callback(FakeInteraction()))
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertEqual(
            sessions.get(session_id).selection.bundle_pronunciation_map,
            {0: SECOND_READING},
        )

    def test_selection_refreshes_target_state_and_redraws_update_action(self) -> None:
        original = selective_preview()
        refreshed = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        BASE_NOTE_KEY,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                )
            )
        )
        sessions, session_id = store_selection(original)
        container = SelectiveViewContainer()
        context = selective_context()
        menu = BundlePronunciationMenu(
            session_id,
            0,
            row=1,
            sessions=sessions,
            container=container,
            context=context,
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id,
                sessions=sessions,
                container=container,
                context=context,
            ),
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        def refresh_after_ack(*args, **kwargs):
            self.assertEqual(len(interaction.response.edits), 1)
            self.assertEqual(
                len(interaction.response.edits[-1]["view"].children),
                0,
            )
            del args, kwargs
            return refreshed

        with (
            patch(
                "tests.helpers.selective_add_views.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "pronunciation.prepare_card_state_targets_for_request",
                side_effect=refresh_after_ack,
            ) as refresh,
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(selection.bundle_pronunciation_map, {0: SECOND_READING})
        self.assertIs(selection.preview, refreshed)
        self.assertEqual(
            refresh.call_args.kwargs,
            {
                "bundle_pronunciations": {0: SECOND_READING},
                "sense_pronunciations": {},
            },
        )
        redrawn = interaction.message.edits[-1]["view"]
        self.assertIn("Keep as one card", buttons_by_label(redrawn))

    def test_refresh_failure_keeps_prior_selection_and_explains_retry(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        menu = BundlePronunciationMenu(
            session_id,
            0,
            row=1,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        with (
            patch(
                "tests.helpers.selective_add_views.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "pronunciation.prepare_card_state_targets_for_request",
                side_effect=RuntimeError("Anki unavailable"),
            ),
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(selection.bundle_pronunciation_map, {})
        self.assertIs(selection.preview, preview)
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

    def test_superseded_refresh_does_not_overwrite_newer_selection(self) -> None:
        original = selective_preview()
        refreshed = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        BASE_NOTE_KEY,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                )
            )
        )
        sessions, session_id = store_selection(original)
        menu = BundlePronunciationMenu(
            session_id,
            0,
            row=1,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        def refresh(*args, **kwargs):
            del args, kwargs
            sessions.update(
                session_id,
                lambda selection: selection.with_bundle_pronunciation(
                    0,
                    FIRST_READING,
                ),
            )
            return refreshed

        with (
            patch(
                "tests.helpers.selective_add_views.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "pronunciation.prepare_card_state_targets_for_request",
                side_effect=refresh,
            ),
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(selection.bundle_pronunciation_map, {0: FIRST_READING})
        self.assertIs(selection.preview, original)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": (
                        "This preview changed while its card state was refreshing. "
                        "Choose the pronunciation again."
                    ),
                    "ephemeral": True,
                }
            ],
        )

    def test_refresh_claim_blocks_cancel_until_completion(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        menu = BundlePronunciationMenu(
            session_id,
            0,
            row=1,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
            preview_view_factory=lambda: SelectiveAddPreviewView(
                session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
            ),
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        def refresh(*args, **kwargs):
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
                "pronunciation.prepare_card_state_targets_for_request",
                side_effect=refresh,
            ),
        ):
            asyncio.run(menu.callback(interaction))

        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(
            sessions.get(session_id).selection.bundle_pronunciation_map,
            {0: SECOND_READING},
        )


if __name__ == "__main__":
    unittest.main()
