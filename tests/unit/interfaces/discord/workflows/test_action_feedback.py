"""Progress delivery cannot admit hidden work or revive a superseded panel."""

import unittest
from unittest.mock import AsyncMock

import discord

from anki_builder_app.interfaces.discord.workflows.action_feedback import ActionFeedback, PrivateActionProgress
from tests.helpers.discord_callbacks import FakeDiscordInteraction


class ActionFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_queue_notice_cannot_replace_terminal_private_status(self):
        interaction = FakeDiscordInteraction()
        progress = PrivateActionProgress(interaction)
        await progress.update("Waiting for Anki…")
        await progress.finish("Saved.")
        await progress.update("Waiting for Anki…")
        self.assertEqual([edit["content"] for edit in interaction.message.edits], ["Waiting for Anki…", "Saved."])

    async def test_failed_initial_ack_does_not_start_work_or_leave_a_claim(self):
        feedback = ActionFeedback()
        view = discord.ui.View()
        interaction = FakeDiscordInteraction()
        interaction.response.edit_message = AsyncMock(side_effect=RuntimeError("disconnected"))
        calls = []
        async with feedback.panel(interaction, view, "Saving…", current=lambda: True) as admitted:
            if admitted:
                calls.append("write")
        self.assertEqual(calls, [])
        self.assertEqual(feedback.label, "")
        self.assertTrue(interaction.response.sent_messages[-1]["ephemeral"])
        view.stop()

    async def test_late_failure_does_not_restore_a_superseded_panel(self):
        feedback = ActionFeedback()
        view = discord.ui.View()
        interaction = FakeDiscordInteraction()
        current = True
        async with feedback.panel(interaction, view, "Loading…", current=lambda: current) as admitted:
            self.assertTrue(admitted)
            current = False
            raise RuntimeError("provider unavailable")
        self.assertEqual(interaction.message.edits, [])
        self.assertTrue(interaction.followup.sent[-1]["ephemeral"])
        self.assertEqual(feedback.label, "")
        view.stop()
