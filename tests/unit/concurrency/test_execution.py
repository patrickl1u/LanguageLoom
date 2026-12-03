"""Tests for fair provider and mutation execution lanes."""

from __future__ import annotations

import asyncio
from threading import Event
import unittest

from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.concurrency.config import MutationWorkConfig, ProviderWorkConfig
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor


class MutationExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_active_and_one_waiting_mutation_per_user(self) -> None:
        executor = MutationExecutor(MutationWorkConfig(2, 2, 1, 1))
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = Event()

        def blocked() -> str:
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test did not release mutation")
            return "active"

        active = asyncio.create_task(executor.run(1, blocked))
        waiting: asyncio.Task[str] | None = None
        try:
            await asyncio.wait_for(entered.wait(), 5)
            waiting = asyncio.create_task(executor.run(1, lambda: "waiting"))
            await asyncio.sleep(0)

            with self.assertRaisesRegex(
                BlockingWorkBusyError,
                "already active or waiting",
            ):
                await executor.run(1, lambda: "excess")

            self.assertEqual(
                await asyncio.wait_for(executor.run(2, lambda: "other"), 5),
                "other",
            )
        finally:
            release.set()
            await asyncio.gather(active, *(task for task in (waiting,) if task))
            await executor.aclose()


class ProviderExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_users_burst_leaves_workers_for_other_users(self) -> None:
        executor = ProviderExecutor(ProviderWorkConfig(4, 8, 2, 2))
        loop = asyncio.get_running_loop()
        entered = [asyncio.Event(), asyncio.Event()]
        release = Event()

        def blocked(index: int) -> str:
            loop.call_soon_threadsafe(entered[index].set)
            if not release.wait(5):
                raise TimeoutError("test did not release provider")
            return f"active-{index}"

        active = [
            asyncio.create_task(executor.run(1, blocked, index))
            for index in range(2)
        ]
        waiting: list[asyncio.Task[str]] = []
        try:
            await asyncio.gather(
                *(asyncio.wait_for(event.wait(), 5) for event in entered)
            )
            waiting = [
                asyncio.create_task(executor.run(1, lambda: "waiting"))
                for _ in range(2)
            ]
            await asyncio.sleep(0)

            with self.assertRaisesRegex(BlockingWorkBusyError, "capacity is full"):
                await executor.run(1, lambda: "excess")

            results = await asyncio.gather(
                executor.run(2, lambda: "other-2"),
                executor.run(3, lambda: "other-3"),
            )
            self.assertEqual(results, ["other-2", "other-3"])
        finally:
            release.set()
            await asyncio.gather(*active, *waiting, return_exceptions=True)
            await executor.aclose()


if __name__ == "__main__":
    unittest.main()
