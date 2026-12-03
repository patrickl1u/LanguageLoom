"""Dedicated executor and drain behavior protect foreground bot work."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest

from anki_builder_app.audio_refresh.runner import AudioRefreshBackgroundRunner


class _BlockingCycle:
    def __init__(self, loop):
        self.loop = loop
        self.started = asyncio.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0
        self.thread = None
        self.dependencies_closed = False
        self.used_closed_dependencies = False

    def run_once(self):
        self.calls += 1
        self.thread = threading.current_thread()
        self.loop.call_soon_threadsafe(self.started.set)
        if not self.release.wait(5):
            raise AssertionError("test did not release worker")
        self.used_closed_dependencies |= self.dependencies_closed
        self.finished.set()
        return True


class AudioRefreshBackgroundRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_runs_with_foreground_executor_busy_and_owns_its_thread(self):
        loop = asyncio.get_running_loop()
        foreground = ThreadPoolExecutor(max_workers=1, thread_name_prefix="foreground-test")
        loop.set_default_executor(foreground)
        occupied = asyncio.Event()
        release_foreground = threading.Event()
        def foreground_operation():
            loop.call_soon_threadsafe(occupied.set)
            if not release_foreground.wait(5):
                raise AssertionError("test did not release foreground")
        foreground_future = loop.run_in_executor(None, foreground_operation)
        worker = _BlockingCycle(loop)
        runner = AudioRefreshBackgroundRunner(worker, enabled=True, poll_interval_seconds=60)
        try:
            await asyncio.wait_for(occupied.wait(), 2)
            runner.start()
            await asyncio.wait_for(worker.started.wait(), 2)
            self.assertFalse(foreground_future.done())
            self.assertTrue(worker.thread.name.startswith("audio-refresh"))
            worker.release.set()
            await asyncio.wait_for(runner.stop(), 2)
            self.assertFalse(worker.thread.is_alive())
        finally:
            worker.release.set()
            release_foreground.set()
            await runner.stop()
            await asyncio.wait_for(foreground_future, 2)
            foreground.shutdown(wait=True)

    async def test_cancelled_shutdown_drains_current_unit_before_dependencies_close(self):
        worker = _BlockingCycle(asyncio.get_running_loop())
        runner = AudioRefreshBackgroundRunner(worker, enabled=True, poll_interval_seconds=60)
        stop_task = None
        try:
            runner.start()
            runner.start()
            await asyncio.wait_for(worker.started.wait(), 2)
            stop_task = asyncio.create_task(runner.stop())
            await asyncio.sleep(0)
            stop_task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(stop_task.done())
            self.assertFalse(worker.finished.is_set())
            # The event loop can continue serving work while shutdown drains.
            self.assertEqual(await asyncio.to_thread(lambda: "foreground-ready"), "foreground-ready")
            stop_task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(stop_task.done())
            worker.release.set()
            await asyncio.wait_for(stop_task, 2)
            worker.dependencies_closed = True
            self.assertEqual(worker.calls, 1)
            self.assertTrue(worker.finished.is_set())
            self.assertFalse(worker.used_closed_dependencies)
            self.assertFalse(worker.thread.is_alive())
        finally:
            worker.release.set()
            if stop_task is not None:
                await asyncio.wait_for(stop_task, 2)
            await runner.stop()

    async def test_idle_and_disabled_runners_stop_without_waiting_for_poll_interval(self):
        loop = asyncio.get_running_loop()
        called = asyncio.Event()
        class Idle:
            calls = 0
            def run_once(self):
                self.calls += 1
                loop.call_soon_threadsafe(called.set)
                return False
        idle = Idle()
        disabled = AudioRefreshBackgroundRunner(idle, enabled=False)
        disabled.start()
        await disabled.stop()
        self.assertEqual(idle.calls, 0)
        runner = AudioRefreshBackgroundRunner(idle, enabled=True, poll_interval_seconds=60)
        try:
            runner.start()
            await asyncio.wait_for(called.wait(), 2)
            await asyncio.wait_for(runner.stop(), 2)
            self.assertEqual(idle.calls, 1)
        finally:
            await runner.stop()

    async def test_failure_log_excludes_provider_exception_messages(self):
        loop = asyncio.get_running_loop()
        called = asyncio.Event()
        class Failure:
            def run_once(self):
                loop.call_soon_threadsafe(called.set)
                raise RuntimeError("private-provider-payload-canary")
        runner = AudioRefreshBackgroundRunner(Failure(), enabled=True, poll_interval_seconds=60)
        try:
            with self.assertLogs("anki_builder_app.audio_refresh.runner", level="WARNING") as captured:
                runner.start()
                await asyncio.wait_for(called.wait(), 2)
                await asyncio.wait_for(runner.stop(), 2)
            self.assertIn("RuntimeError", " ".join(captured.output))
            self.assertNotIn("private-provider-payload-canary", " ".join(captured.output))
        finally:
            await runner.stop()


if __name__ == "__main__":
    unittest.main()
