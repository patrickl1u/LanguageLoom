"""Concurrent Discord delivery preserves the latest reserved preview revision."""

import asyncio
import unittest

from anki_builder_app.interfaces.discord.workflows.preview_message import (
    PreviewMessage,
)


class PreviewMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_edit_and_queued_retirement_cannot_overwrite_replacement(
        self,
    ):
        started = asyncio.Event()
        release = asyncio.Event()

        class Message:
            def __init__(self):
                self.contents = []

            async def edit(self, **payload):
                if payload["content"] == "old":
                    started.set()
                    await release.wait()
                self.contents.append(payload["content"])

        delivered = Message()
        owner = PreviewMessage(delivered, 1)
        old = asyncio.create_task(owner.edit(1, content="old"))
        await asyncio.wait_for(started.wait(), 1)
        stale_close = asyncio.create_task(owner.retire(1, "expired"))
        owner.advance(2)
        replacement = asyncio.create_task(owner.edit(2, content="new"))
        release.set()
        await asyncio.gather(old, stale_close, replacement)
        self.assertEqual(delivered.contents, ["old", "new"])
        self.assertTrue(await owner.edit(2, content="still usable"))

    async def test_fallback_delivery_is_the_message_retired(self):
        from tests.helpers.discord_callbacks import FakeDiscordMessage
        original, fallback = FakeDiscordMessage(), FakeDiscordMessage()
        owner = PreviewMessage(original, 1)
        async def send(content, **kwargs):
            self.assertTrue(kwargs["wait"])
            return fallback
        self.assertTrue(await owner.send_replacement(1, send, "ready"))
        await owner.retire(1, "expired")
        await owner.retire(1, "expired again")
        self.assertEqual(original.edits, [])
        self.assertEqual(fallback.edits, [{"content": "expired", "view": None}])
