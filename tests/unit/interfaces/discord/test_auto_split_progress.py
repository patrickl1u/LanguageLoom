from __future__ import annotations

import asyncio
import unittest

from anki_builder_app.content.auto_split.execution import (
    AutoSplitWorkProgress,
    AutoSplitWorkState,
)
from anki_builder_app.interfaces.discord.auto_split_progress import (
    auto_split_progress_content,
    thread_progress_callback,
)


class AutoSplitProgressTests(unittest.IsolatedAsyncioTestCase):
    def test_typed_queue_and_running_feedback_is_content_free(self) -> None:
        queued = auto_split_progress_content(
            AutoSplitWorkProgress(
                AutoSplitWorkState.QUEUED,
                position=2,
                estimated_wait_seconds=100,
            )
        )
        running = auto_split_progress_content(
            AutoSplitWorkProgress(AutoSplitWorkState.RUNNING)
        )

        self.assertEqual(
            queued,
            "Auto-Split is queued (position 2; about 100 seconds). "
            "Nothing has been saved yet.",
        )
        self.assertEqual(
            running,
            "Generating reviewed split recommendations... Nothing has been saved yet.",
        )
        self.assertIsNone(
            auto_split_progress_content(
                AutoSplitWorkProgress(AutoSplitWorkState.BUSY)
            )
        )
        self.assertIsNone(auto_split_progress_content("raw content"))

    async def test_thread_callback_returns_updates_to_originating_loop(self) -> None:
        updates: list[str] = []
        received = asyncio.Event()

        async def edit(content: str) -> None:
            updates.append(content)
            received.set()

        callback = thread_progress_callback(asyncio.get_running_loop(), edit)
        await asyncio.to_thread(
            callback,
            AutoSplitWorkProgress(
                AutoSplitWorkState.QUEUED,
                position=1,
                estimated_wait_seconds=50,
            ),
        )
        await asyncio.wait_for(received.wait(), 1)
        self.assertEqual(len(updates), 1)
        self.assertNotIn("user", updates[0].casefold())


if __name__ == "__main__":
    unittest.main()
