"""Receipt updates keep one message, preserve controls, and stop when obsolete."""

import asyncio
from dataclasses import replace
import unittest


from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity, PostWriteSyncOutcome, PostWriteSyncState, pending_mutation,
    PreWriteSyncOutcome, PreWriteSyncState,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload
from anki_builder_app.interfaces.discord.workflows.sync_feedback import DiscordSyncFeedback
from anki_builder_app.interfaces.sync_status import render_mutation_sync
from anki_builder_app.user_sync.status import UserSyncStatus


class _Statuses:
    def __init__(self, *states):
        self.states = list(states)
        self.calls = []

    def for_discord_user(self, user_id, *, mutation_id):
        self.calls.append((user_id, mutation_id))
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]


class _Message:
    id = 7

    def __init__(self):
        self.content = ""
        self.embeds = []
        self.edits = []
        self.delivered = asyncio.Event()
        self.fetched = asyncio.Event()
        self.fetch_error = False
        self.controls = object()

    async def send(self, content, **kwargs):
        self.content = content
        self.embeds = kwargs.get("embeds", [])
        return self

    async def fetch(self):
        self.fetched.set()
        if self.fetch_error:
            raise LookupError("message deleted")
        return self

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        self.content = kwargs.get("content", self.content)
        self.embeds = kwargs.get("embeds", self.embeds)
        self.delivered.set()
        return self


def _mutation():
    return replace(pending_mutation(MutationIdentity("mutation-a"), pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)), sync=PostWriteSyncOutcome(
        PostWriteSyncState.MEDIA_PENDING, sync_job_id="media-job"
    ))


class SyncFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_retries_update_same_message_then_completion(self):
        statuses = _Statuses(
            UserSyncStatus("media_pending"), UserSyncStatus("media_pending"),
            UserSyncStatus("media_pending", retrying=True), UserSyncStatus("synchronized"),
        )
        message = _Message()
        polls = []
        async def tick(seconds):
            polls.append(seconds)
        feedback = DiscordSyncFeedback(statuses, sleep=tick)
        result = _mutation()
        await feedback.send(message.send, DiscordMessagePayload(content="Added.\n" + render_mutation_sync(result)), user_id=123, mutation=result)
        # First changed state, then the terminal update; no live timers/network.
        await message.delivered.wait()
        message.delivered.clear()
        await message.delivered.wait()
        await feedback.aclose()
        self.assertEqual(len(message.edits), 2)
        self.assertIn("retry automatically", message.edits[0]["content"])
        self.assertIn("Card and audio synced", message.content)
        self.assertTrue(all("view" not in edit for edit in message.edits))
        self.assertEqual(polls, [5, 5, 5])
        self.assertTrue(all(call == (123, "mutation-a") for call in statuses.calls))

    async def test_replaced_or_deleted_message_stops_without_a_new_chat_message(self):
        for deleted in (False, True):
            with self.subTest(deleted=deleted):
                message = _Message()
                async def tick(_seconds, message=message, deleted=deleted):
                    message.content = "This add was undone."
                    message.fetch_error = deleted
                feedback = DiscordSyncFeedback(_Statuses(UserSyncStatus("media_pending"), UserSyncStatus("synchronized")), sleep=tick)
                result = _mutation()
                await feedback.send(message.send, DiscordMessagePayload(content=render_mutation_sync(result)), user_id=123, mutation=result)
                await message.fetched.wait()
                await feedback.aclose()
                self.assertEqual(message.edits, [])
                self.assertEqual(message.content, "This add was undone.")

    async def test_expiry_keeps_status_guidance_and_durable_work(self):
        message = _Message()
        elapsed = 0
        done = asyncio.Event()
        async def tick(seconds):
            nonlocal elapsed
            elapsed += seconds
            if elapsed == 600:
                done.set()
        feedback = DiscordSyncFeedback(_Statuses(UserSyncStatus("media_pending")), sleep=tick, clock=lambda: elapsed)
        result = _mutation()
        await feedback.send(message.send, DiscordMessagePayload(content=render_mutation_sync(result)), user_id=123, mutation=result)
        await done.wait()
        await feedback.aclose()
        self.assertIn("/anki_status", message.content)
        self.assertEqual(message.edits, [])
        self.assertEqual(elapsed, 600)

    async def test_immediate_terminal_failure_is_clear_and_not_polled(self):
        async def no_poll(_seconds):
            self.fail("terminal receipt must not poll")
        message = _Message()
        feedback = DiscordSyncFeedback(_Statuses(UserSyncStatus("media_failed")), sleep=no_poll)
        result = _mutation()
        await feedback.send(message.send, DiscordMessagePayload(content=render_mutation_sync(result)), user_id=123, mutation=result)
        await feedback.aclose()
        self.assertIn("audio upload failed", message.content)
        self.assertIn("do not add the card again", message.content)

    async def test_shutdown_and_undo_cancel_a_waiting_observer(self):
        for undo in (False, True):
            with self.subTest(undo=undo):
                waiting = asyncio.Event()
                blocked = asyncio.Event()
                async def wait(_seconds, waiting=waiting, blocked=blocked):
                    waiting.set()
                    await blocked.wait()
                message = _Message()
                feedback = DiscordSyncFeedback(_Statuses(UserSyncStatus("media_pending")), sleep=wait)
                result = _mutation()
                await feedback.send(message.send, DiscordMessagePayload(content=render_mutation_sync(result)), user_id=123, mutation=result)
                await waiting.wait()
                if undo:
                    await feedback.cancel_message(message.id)
                await feedback.aclose()
                self.assertEqual(message.edits, [])
