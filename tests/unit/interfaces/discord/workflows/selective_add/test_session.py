"""Selective-add session ownership and terminal-delivery tests."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from anki_builder_app.interfaces.discord.workflows.selective_add.session import (
    check_live_session_owner,
    deliver_terminal_status,
)
from tests.helpers.selective_add_views import (
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction, FakeDiscordMessage


class SelectiveSessionOwnershipTests(unittest.TestCase):
    def test_same_user_cannot_replay_component_in_another_guild(self) -> None:
        sessions, session_id = store_selection(selective_preview())
        interaction = FakeDiscordInteraction(user_id=123, guild_id=999)

        allowed = asyncio.run(
            check_live_session_owner(interaction, session_id, sessions)
        )

        self.assertFalse(allowed)
        self.assertEqual(
            interaction.response.sent_messages,
            [{
                "content": "This session belongs to a different server context.",
                "ephemeral": True,
            }],
        )

    def test_expired_modal_session_is_rejected(self) -> None:
        sessions, session_id = store_selection(selective_preview())
        sessions.discard(session_id)
        interaction = FakeDiscordInteraction()

        allowed = asyncio.run(
            check_live_session_owner(interaction, session_id, sessions)
        )

        self.assertFalse(allowed)
        self.assertEqual(
            interaction.response.sent_messages,
            [
                {
                    "content": "This add-card session is no longer active.",
                    "ephemeral": True,
                }
            ],
        )


class TerminalStatusDeliveryTests(unittest.TestCase):
    def test_successful_edit_clears_controls_without_followup(self) -> None:
        interaction = FakeDiscordInteraction()

        asyncio.run(
            deliver_terminal_status(
                interaction,
                "Cards saved.",
                operation="test completion",
            )
        )

        self.assertEqual(
            interaction.message.edits,
            [{"content": "Cards saved.", "embeds": [], "view": None}],
        )
        self.assertEqual(interaction.followup.sent, [])

    def test_failed_edit_is_logged_and_falls_back_to_followup(self) -> None:
        interaction = FakeDiscordInteraction(
            message=FakeDiscordMessage(
                raise_edit=RuntimeError("Discord edit failed")
            )
        )

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add."
            "session.LOGGER.exception"
        ) as logged:
            asyncio.run(
                deliver_terminal_status(
                    interaction,
                    "Cards were saved. Do not retry the write.",
                    operation="test completion",
                )
            )

        logged.assert_called_once()
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": "Cards were saved. Do not retry the write."
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
