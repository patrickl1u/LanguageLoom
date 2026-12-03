"""Lookup work stays bounded and does not surrender live worker ownership."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from threading import Event
import unittest

from anki_builder_app.concurrency.blocking import BlockingWorkBusyError
from anki_builder_app.concurrency.config import LookupWorkConfig
from anki_builder_app.concurrency.lookup import LookupExecutor


class LookupExecutorTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_burst_leaves_worker_for_other_user_and_bounds_queue(self) -> None:
        pool = LookupExecutor(LookupWorkConfig(2, 1, 1))
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = Event()
        queued_started = Event()

        def blocked():
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test did not release worker")
            return "first"

        async def queued(started):
            started.set()
            return await pool.run(1, queued_started.set)

        first = asyncio.create_task(pool.run(1, blocked))
        tasks = [first]
        try:
            await asyncio.wait_for(entered.wait(), 5)
            started = asyncio.Event()
            second = asyncio.create_task(queued(started))
            tasks.append(second)
            await asyncio.wait_for(started.wait(), 5)
            self.assertFalse(queued_started.is_set())
            self.assertEqual(await asyncio.wait_for(pool.run(2, lambda: "other"), 5), "other")
            with self.assertRaises(BlockingWorkBusyError):
                await pool.run(1, lambda: "over pending capacity")
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second
            self.assertEqual(await pool.run(2, lambda: "capacity recovered"), "capacity recovered")
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await pool.aclose()

    async def test_cancellation_and_shutdown_wait_for_worker_and_keep_request_context(self) -> None:
        pool = LookupExecutor(LookupWorkConfig(1, 1, 1))
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        release = Event()
        identity = ContextVar("request_identity", default="wrong")
        observed = []

        def blocked():
            observed.append(identity.get())
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test did not release worker")

        identity.set("first request")
        job = asyncio.create_task(pool.run(1, blocked))
        closing_started = asyncio.Event()

        async def close():
            closing_started.set()
            await pool.aclose()

        try:
            await asyncio.wait_for(entered.wait(), 5)
            job.cancel()
            closing = asyncio.create_task(close())
            await asyncio.wait_for(closing_started.wait(), 5)
            self.assertFalse(job.done())
            self.assertFalse(closing.done())
            with self.assertRaisesRegex(RuntimeError, "closed"):
                await pool.run(2, lambda: None)
        finally:
            release.set()
            await asyncio.gather(job, return_exceptions=True)
            await pool.aclose()
        await closing
        self.assertTrue(job.cancelled())
        self.assertEqual(observed, ["first request"])

    async def test_worker_failure_releases_capacity_and_later_context_is_independent(self) -> None:
        pool = LookupExecutor(LookupWorkConfig(1, 0, 1))
        identity = ContextVar("request_identity", default="none")

        def fail():
            identity.set("worker mutation")
            raise ValueError("provider failed")

        try:
            with self.assertRaisesRegex(ValueError, "provider failed"):
                await pool.run(1, fail)
            identity.set("next request")
            self.assertEqual(await pool.run(2, identity.get), "next request")
        finally:
            await pool.aclose()

    async def test_worker_cancelled_error_terminates_and_releases_capacity(self) -> None:
        pool = LookupExecutor(LookupWorkConfig(1, 0, 1))

        def cancelled():
            raise asyncio.CancelledError

        try:
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(pool.run(1, cancelled), timeout=1)
            self.assertEqual(await pool.run(2, lambda: "recovered"), "recovered")
        finally:
            await pool.aclose()

    async def test_shutdown_discards_queued_work_before_closing_threads(self) -> None:
        pool = LookupExecutor(LookupWorkConfig(1, 1, 1))
        loop = asyncio.get_running_loop()
        entered, queued, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
        release, unexpected = Event(), Event()

        def blocked():
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(5):
                raise TimeoutError("test did not release worker")

        async def queue():
            queued.set()
            await pool.run(2, unexpected.set)

        async def close():
            closing.set()
            await pool.aclose()

        first = asyncio.create_task(pool.run(1, blocked))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            second = asyncio.create_task(queue())
            await asyncio.wait_for(queued.wait(), 5)
            closer = asyncio.create_task(close())
            await asyncio.wait_for(closing.wait(), 5)
        finally:
            release.set()
            await first
        with self.assertRaisesRegex(RuntimeError, "closed"):
            await second
        await closer
        self.assertFalse(unexpected.is_set())

    def test_invalid_per_user_limits_are_rejected(self) -> None:
        for per_user in (0, 3):
            with self.subTest(per_user=per_user), self.assertRaises(ValueError):
                LookupWorkConfig(2, 1, per_user)
