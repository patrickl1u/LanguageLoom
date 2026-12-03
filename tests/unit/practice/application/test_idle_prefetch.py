"""Tests for the practice idle passage-prefetch loop."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from threading import Event
import unittest
from unittest.mock import AsyncMock, Mock, patch

from anki_builder_app.practice.application.idle_prefetch import (
    IdlePrefetchSettings,
    PracticeIdlePrefetchLoop,
)
from anki_builder_app.practice.application.prefetch import PassagePrefetchResult


class PracticeIdlePrefetchLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_drains_real_worker_and_repeated_stop_does_not_start_work(self):
        entered, release, finished = Event(), Event(), Event()
        def prefetch(*args, **kwargs):
            entered.set()
            try:
                if not release.wait(3):
                    raise AssertionError("worker was not released")
                return _result()
            finally:
                finished.set()
        prefetcher = SimpleNamespace(prefetch_for_user=Mock(side_effect=prefetch))
        loop = _loop(prefetcher=prefetcher)
        loop.start()
        stopping = None
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            stopping = asyncio.create_task(loop.stop())
            done, _ = await asyncio.wait({stopping}, timeout=0.02)
            self.assertFalse(done, "stop returned while its worker still owned dependencies")
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait, 2))
            if stopping is not None:
                await stopping
            await loop.stop()
        self.assertIsNone(await loop.tick())
        prefetcher.prefetch_for_user.assert_called_once()

    async def test_configuration_requires_enabled_user(self) -> None:
        self.assertFalse(_loop(enabled=False, user_id=1).configured)
        self.assertFalse(_loop(enabled=True, user_id=None).configured)
        self.assertTrue(_loop(enabled=True, user_id=1).configured)

    async def test_cancelled_stop_retains_worker_for_later_drain(self):
        entered, release, finished = Event(), Event(), Event()
        def prefetch(*args, **kwargs):
            entered.set()
            try:
                if not release.wait(3):
                    raise AssertionError("worker was not released")
                return _result()
            finally:
                finished.set()
        loop = _loop(prefetcher=SimpleNamespace(prefetch_for_user=prefetch))
        loop.start()
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(0.02):
                    await loop.stop()
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            await loop.stop()
        self.assertTrue(finished.is_set())

    async def test_start_creates_one_task_and_restarts_completed_task(self) -> None:
        loop = _loop()
        active = Mock(done=Mock(return_value=False))
        completed = Mock(done=Mock(return_value=True))

        with patch("anki_builder_app.practice.application.idle_prefetch.asyncio.create_task") as create:
            create.return_value = active
            loop.start()
            loop.start()
            self.assertEqual(create.call_count, 1)
            loop._task = completed
            loop.start()

        self.assertEqual(create.call_count, 2)
        for call in create.call_args_list:
            call.args[0].close()

    async def test_stop_is_idempotent_and_waits_for_cancelled_task(self) -> None:
        loop = _loop()
        await loop.stop()
        task = asyncio.create_task(asyncio.sleep(60))
        loop._task = task

        await loop.stop()

        self.assertTrue(task.cancelled())

    async def test_tick_skips_disabled_and_warm_cache(self) -> None:
        disabled = _loop(enabled=False)
        self.assertIsNone(await disabled.tick())
        cache = SimpleNamespace(ready_count_for_user=Mock(return_value=3))
        prefetcher = SimpleNamespace(prefetch_for_user=Mock())
        warm = _loop(cache=cache, prefetcher=prefetcher)

        with patch(
            "anki_builder_app.practice.application.idle_prefetch.asyncio.to_thread",
            new=_run_inline,
        ):
            self.assertIsNone(await warm.tick())
        prefetcher.prefetch_for_user.assert_not_called()

    async def test_tick_prefetches_with_configured_batch_arguments(self) -> None:
        result = _result()
        cache = SimpleNamespace(ready_count_for_user=Mock(return_value=0))
        prefetcher = SimpleNamespace(prefetch_for_user=Mock(return_value=result))
        loop = _loop(cache=cache, prefetcher=prefetcher)

        with patch(
            "anki_builder_app.practice.application.idle_prefetch.asyncio.to_thread",
            new=_run_inline,
        ):
            self.assertEqual(await loop.tick(), result)
        prefetcher.prefetch_for_user.assert_called_once_with(
            1,
            card_limit=4,
            passages_per_card=2,
            generate_questions=True,
            stop_requested=loop._stop_requested.is_set,
        )

    async def test_run_recovers_from_tick_error_before_next_sleep(self) -> None:
        loop = _loop()
        loop.tick = AsyncMock(side_effect=RuntimeError("failed"))
        sleeps = AsyncMock(side_effect=[None, asyncio.CancelledError()])

        with (
            patch("anki_builder_app.practice.application.idle_prefetch.asyncio.sleep", new=sleeps),
            patch("builtins.print") as output,
        ):
            with self.assertRaises(asyncio.CancelledError):
                await loop._run()

        output.assert_called_once()
        self.assertIn("failed", output.call_args.args[0])


def _loop(
    *,
    enabled: bool = True,
    user_id: int | None = 1,
    cache=None,
    prefetcher=None,
) -> PracticeIdlePrefetchLoop:
    settings = IdlePrefetchSettings(
        enabled=enabled,
        user_id=user_id,
        interval_seconds=30,
        initial_delay_seconds=0,
        ready_threshold=3,
        card_limit=4,
        passages_per_card=2,
        generate_questions=True,
    )
    return PracticeIdlePrefetchLoop(
        settings,
        cache or SimpleNamespace(ready_count_for_user=Mock(return_value=0)),
        prefetcher or SimpleNamespace(prefetch_for_user=Mock(return_value=_result())),
    )


def _result() -> PassagePrefetchResult:
    return PassagePrefetchResult(1, 1, 1, 0, 1)


async def _run_inline(function, /, *args, **kwargs):
    return function(*args, **kwargs)


if __name__ == "__main__":
    unittest.main()
