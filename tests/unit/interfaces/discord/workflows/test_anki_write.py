"""Observable ownership and progress contracts for Discord Anki callbacks."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock

from anki_builder_app.anki_runtime.admission import AnkiAdmissionProgress
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    ANKI_WAITING_MESSAGE,
    admission_feedback,
    complete_write,
)


class AnkiWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_gather_terminates_after_children_settle(self) -> None:
        started = asyncio.Event()
        finalized = asyncio.Event()

        async def child() -> None:
            started.set()
            try:
                await asyncio.Future()
            finally:
                finalized.set()

        group = asyncio.gather(child())
        waiter = asyncio.create_task(complete_write(group))
        await asyncio.wait_for(started.wait(), timeout=1)
        group.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(waiter, timeout=1)
        self.assertTrue(finalized.is_set())

    async def test_cancellation_waits_for_write_and_finalization(self) -> None:
        started = asyncio.Event()
        finish = asyncio.Event()
        finalized = asyncio.Event()

        async def write() -> str:
            started.set()
            await finish.wait()
            finalized.set()
            return "committed"

        task = asyncio.create_task(complete_write(write()))
        await started.wait()
        task.cancel()
        turn = asyncio.Event()
        asyncio.get_running_loop().call_soon(turn.set)
        await turn.wait()
        self.assertFalse(task.done())
        self.assertFalse(finalized.is_set())
        task.cancel()
        finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(finalized.is_set())

    async def test_progress_from_worker_thread_posts_only_one_neutral_notice(self) -> None:
        posted = asyncio.Event()

        async def send(*args, **kwargs) -> None:
            posted.set()

        sender = AsyncMock(side_effect=send)
        progress = admission_feedback(sender)
        await asyncio.to_thread(progress, AnkiAdmissionProgress("waiting", 0.0, 300.0))
        sender.assert_not_awaited()
        await asyncio.to_thread(progress, AnkiAdmissionProgress("waiting", 30.0, 270.0))
        await posted.wait()
        await asyncio.to_thread(progress, AnkiAdmissionProgress("waiting", 60.0, 240.0))
        await asyncio.to_thread(progress, AnkiAdmissionProgress("acquired", 65.0, 235.0))
        sender.assert_awaited_once_with(ANKI_WAITING_MESSAGE)

    async def test_feedback_failure_is_content_free_and_does_not_fail_admission(self) -> None:
        delivered = asyncio.Event()

        async def fail(*args, **kwargs) -> None:
            delivered.set()
            raise RuntimeError("private-card-content and credential-value")

        progress = admission_feedback(AsyncMock(side_effect=fail))
        with self.assertLogs(
            "anki_builder_app.interfaces.discord.workflows.anki_write", "WARNING"
        ) as logs:
            progress(AnkiAdmissionProgress("waiting", 30.0, 270.0))
            await delivered.wait()
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("private-card-content", logs.output[0])
        self.assertNotIn("credential-value", logs.output[0])
