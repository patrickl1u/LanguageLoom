"""Spelling choices share admission with cancel and recover after failed ACKs."""
import asyncio
import unittest
from unittest.mock import AsyncMock

from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import DictionaryMatchConfirmation
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import SelectiveAddSessionService
from anki_builder_app.interfaces.discord.workflows.selective_add.confirmation import DictionaryMatchConfirmationView
from anki_builder_app.languages.packs import DictionarySuggestion
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.selective_add_views import SelectiveViewContainer, buttons_by_label, selective_context, selective_preview


class ConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_held_lookup_rejects_both_choice_and_cancel_then_retires(self):
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        class Executor:
            async def run(self, user, operation, *args, **kwargs):
                calls.append(kwargs)
                started.set()
                await release.wait()
                return selective_preview()
        services = build_edit_session_services()
        class Container(SelectiveViewContainer):
            def get(self, dependency):
                if dependency is LookupExecutor:
                    return Executor()
                if dependency is SelectiveAddSessionService:
                    return services.selective_add
                return super().get(dependency)
        confirmation = DictionaryMatchConfirmation("input", "input", DictionarySuggestion("suggestion", (), "space-removed"))
        view = DictionaryMatchConfirmationView(Container(), selective_context(), confirmation)
        first_interaction = FakeDiscordInteraction()
        first = asyncio.create_task(buttons_by_label(view)["Use Suggested Form"].callback(first_interaction))
        try:
            await started.wait()
            self.assertEqual(first_interaction.response.edits[0]["view"].children[0].label, "Looking up word…")
            for label in ("Keep Exact Input", "Cancel"):
                competing = FakeDiscordInteraction()
                await buttons_by_label(view)[label].callback(competing)
                self.assertTrue(competing.response.sent_messages[0]["ephemeral"])
                self.assertIn("Please wait", competing.response.sent_messages[0]["content"])
            self.assertEqual(len(calls), 1)
        finally:
            release.set()
            await first
        self.assertTrue(view.is_finished())
        self.assertEqual(len(services.store), 1)
        first_interaction.message.edits[-1]["view"].stop()

    async def test_failed_ack_does_not_start_lookup_and_restores_admission(self):
        calls = []
        class Container(SelectiveViewContainer):
            def get(self, dependency):
                if dependency is LookupExecutor:
                    calls.append(dependency)
                    raise AssertionError("Lookup must not start")
                return super().get(dependency)
        confirmation = DictionaryMatchConfirmation("input", "input", DictionarySuggestion("suggestion", (), "space-removed"))
        view = DictionaryMatchConfirmationView(Container(), selective_context(), confirmation)
        failed = FakeDiscordInteraction()
        failed.response.edit_message = AsyncMock(side_effect=RuntimeError("Discord unavailable"))
        await buttons_by_label(view)["Use Suggested Form"].callback(failed)
        self.assertEqual(calls, [])
        self.assertFalse(view.is_finished())
        cancel = FakeDiscordInteraction()
        await buttons_by_label(view)["Cancel"].callback(cancel)
        self.assertEqual(cancel.response.edits[-1]["content"], "Canceled.")
        self.assertTrue(view.is_finished())
