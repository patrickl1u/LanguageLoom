"""Tests for the user-sync application lifecycle runner."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import AsyncMock, patch

from anki_builder_app.user_sync.runner import (
    SYNC_QUEUE_DRAIN_BATCH_SIZE,
    AnkiUserSyncQueueBackgroundRunner,
)


class AnkiUserSyncQueueBackgroundRunnerTests(
    unittest.IsolatedAsyncioTestCase
):
    async def test_independent_runtime_slot_progresses_while_other_job_is_slow(
        self,
    ) -> None:
        worker = _TwoRuntimeWorker()
        thread_executor = _OwnedThreadExecutor(max_workers=2)
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=60,
            max_concurrent_runtimes=2,
        )
        try:
            with patch(
                "anki_builder_app.user_sync.runner.asyncio.to_thread",
                side_effect=thread_executor.run,
            ):
                runner.start()
                await _wait_for_thread_event(worker.slow_started)
                await _wait_for_thread_event(worker.primary_finished)

                self.assertFalse(worker.slow_finished.is_set())
                stop_task = asyncio.create_task(runner.stop())
                await asyncio.sleep(0)
                self.assertFalse(stop_task.done())
                worker.release_slow.set()
                await asyncio.wait_for(stop_task, timeout=1)
        finally:
            worker.release_slow.set()
            thread_executor.close()

        self.assertTrue(worker.slow_finished.is_set())
        self.assertGreaterEqual(worker.calls, 2)

    async def test_stop_waits_for_the_active_job_without_starting_another(
        self,
    ) -> None:
        dependency = _DependencyProbe()
        worker = _BlockingWorker(dependency=dependency)
        thread_executor = _OwnedThreadExecutor()
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=60,
        )
        try:
            with patch(
                "anki_builder_app.user_sync.runner.asyncio.to_thread",
                side_effect=thread_executor.run,
            ):
                runner.start()
                first_task = runner._task
                runner.start()
                await _wait_for_thread_event(worker.started)

                stop_task = asyncio.create_task(runner.stop())
                await asyncio.sleep(0)

                self.assertFalse(stop_task.done())
                self.assertFalse(worker.finished.is_set())
                worker.release.set()
                await asyncio.wait_for(stop_task, timeout=1)
                self.assertTrue(worker.finished.is_set())

                dependency.close()
        finally:
            worker.release.set()
            thread_executor.close()

        self.assertIs(runner._task, None)
        self.assertIsNotNone(first_task)
        self.assertTrue(first_task.done())
        self.assertFalse(first_task.cancelled())
        self.assertEqual(worker.batch_sizes, [SYNC_QUEUE_DRAIN_BATCH_SIZE])
        self.assertEqual(worker.claims, 1)
        self.assertFalse(worker.used_closed_dependency)
        self.assertEqual(SYNC_QUEUE_DRAIN_BATCH_SIZE, 1)

    async def test_stop_wakes_an_idle_poll_immediately(self) -> None:
        worker = _RecordingWorker()
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=60,
        )
        thread_executor = _OwnedThreadExecutor()

        try:
            with patch(
                "anki_builder_app.user_sync.runner.asyncio.to_thread",
                side_effect=thread_executor.run,
            ):
                runner.start()
                await _wait_for_thread_event(worker.called)
                await asyncio.wait_for(runner.stop(), timeout=1)
        finally:
            thread_executor.close()

        self.assertIsNone(runner._task)
        self.assertEqual(worker.calls, 1)

    async def test_idle_poll_runs_again_after_the_poll_timeout(self) -> None:
        worker = _RecordingWorker()
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=1,
        )
        thread_executor = _OwnedThreadExecutor()

        try:
            with patch(
                "anki_builder_app.user_sync.runner.asyncio.to_thread",
                side_effect=thread_executor.run,
            ):
                runner.start()
                await _wait_for_thread_event(
                    worker.second_call,
                    timeout_seconds=3,
                )
                await runner.stop()
        finally:
            thread_executor.close()

        self.assertIsNone(runner._task)
        self.assertGreaterEqual(worker.calls, 2)

    async def test_cancelled_stop_still_waits_for_the_active_job(self) -> None:
        dependency = _DependencyProbe()
        worker = _BlockingWorker(dependency=dependency)
        thread_executor = _OwnedThreadExecutor()
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=60,
        )
        try:
            with patch(
                "anki_builder_app.user_sync.runner.asyncio.to_thread",
                side_effect=thread_executor.run,
            ):
                runner.start()
                await _wait_for_thread_event(worker.started)
                stop_task = asyncio.create_task(runner.stop())
                await asyncio.sleep(0)

                stop_task.cancel()
                await asyncio.sleep(0)

                self.assertFalse(stop_task.done())
                stop_task.cancel()
                await asyncio.sleep(0)

                self.assertFalse(stop_task.done())
                worker.release.set()
                await _wait_for_thread_event(
                    worker.finished,
                    timeout_seconds=3,
                )
                await _wait_for_task(stop_task, timeout_seconds=3)
                dependency.close()
        finally:
            worker.release.set()
            thread_executor.close()

        self.assertTrue(worker.finished.is_set())
        self.assertEqual(worker.claims, 1)
        self.assertFalse(worker.used_closed_dependency)

    async def test_disabled_runner_does_not_create_a_task(self) -> None:
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=_RecordingWorker(),
            enabled=False,
            poll_interval_seconds=1,
        )

        runner.start()
        await runner.stop()

        self.assertIsNone(runner._task)

    async def test_worker_failure_is_logged_before_the_next_poll(self) -> None:
        worker = _RecordingWorker()
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=1,
        )

        failure_observed = asyncio.Event()

        async def fail_in_thread(*_args, **_kwargs):
            failure_observed.set()
            raise RuntimeError("worker failed")

        with patch(
            "anki_builder_app.user_sync.runner.logger.exception"
        ) as log_exception, patch(
            "anki_builder_app.user_sync.runner.asyncio.to_thread",
            new=AsyncMock(side_effect=fail_in_thread),
        ):
            runner.start()
            await failure_observed.wait()
            await runner.stop()

        log_exception.assert_called_once_with(
            "Anki user sync queue worker cycle failed",
            extra={"sync_dispatch_lane": 0},
        )

    async def test_due_work_starts_the_next_single_job_without_poll_delay(
        self,
    ) -> None:
        worker = _SequenceWorker(((object(),), ()))
        runner = AnkiUserSyncQueueBackgroundRunner(
            worker=worker,
            enabled=True,
            poll_interval_seconds=60,
        )
        second_job_boundary = asyncio.Event()

        async def run_in_thread(function, *args, **kwargs):
            result = function(*args, **kwargs)
            if len(worker.batch_sizes) == 2:
                second_job_boundary.set()
            return result

        with patch(
            "anki_builder_app.user_sync.runner.asyncio.to_thread",
            side_effect=run_in_thread,
        ):
            runner.start()
            await asyncio.wait_for(second_job_boundary.wait(), timeout=1)
            await runner.stop()

        self.assertEqual(
            worker.batch_sizes,
            [SYNC_QUEUE_DRAIN_BATCH_SIZE, SYNC_QUEUE_DRAIN_BATCH_SIZE],
        )


class _RecordingWorker:
    def __init__(self) -> None:
        self.calls = 0
        self.called = threading.Event()
        self.second_call = threading.Event()

    def run_once(self, *, max_jobs: int) -> tuple[object, ...]:
        self.calls += 1
        self.called.set()
        if self.calls >= 2:
            self.second_call.set()
        if max_jobs != SYNC_QUEUE_DRAIN_BATCH_SIZE:
            raise AssertionError(max_jobs)
        return ()


class _BlockingWorker:
    def __init__(self, *, dependency: _DependencyProbe) -> None:
        self.dependency = dependency
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.batch_sizes: list[int] = []
        self.claims = 0
        self.used_closed_dependency = False

    def run_once(self, *, max_jobs: int) -> tuple[object, ...]:
        self.batch_sizes.append(max_jobs)
        results: list[object] = []
        for _index in range(max_jobs):
            self.claims += 1
            self.used_closed_dependency |= self.dependency.closed
            if self.claims == 1:
                self.started.set()
                if not self.release.wait(timeout=2):
                    raise RuntimeError("test did not release the worker")
            results.append(object())
        self.finished.set()
        return tuple(results)


class _SequenceWorker:
    def __init__(self, results: tuple[tuple[object, ...], ...]) -> None:
        self.results = list(results)
        self.batch_sizes: list[int] = []

    def run_once(self, *, max_jobs: int) -> tuple[object, ...]:
        self.batch_sizes.append(max_jobs)
        return self.results.pop(0)


class _TwoRuntimeWorker:
    """Model two queue claims whose runtime safety is owned by the repository."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls = 0
        self.slow_started = threading.Event()
        self.release_slow = threading.Event()
        self.slow_finished = threading.Event()
        self.primary_finished = threading.Event()

    def run_once(self, *, max_jobs: int) -> tuple[object, ...]:
        if max_jobs != SYNC_QUEUE_DRAIN_BATCH_SIZE:
            raise AssertionError(max_jobs)
        with self._lock:
            self.calls += 1
            call = self.calls
        if call == 1:
            self.slow_started.set()
            if not self.release_slow.wait(timeout=2):
                raise RuntimeError("test did not release the slow runtime")
            self.slow_finished.set()
            return (object(),)
        if call == 2:
            self.primary_finished.set()
            return (object(),)
        return ()


class _DependencyProbe:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _OwnedThreadExecutor:
    def __init__(self, *, max_workers: int = 1) -> None:
        self.executor = ThreadPoolExecutor(max_workers=max_workers)

    async def run(self, function, *args, **kwargs):
        future = self.executor.submit(function, *args, **kwargs)
        return await asyncio.wrap_future(future)

    def close(self) -> None:
        self.executor.shutdown(wait=True, cancel_futures=True)


async def _wait_for_thread_event(
    event: threading.Event,
    *,
    timeout_seconds: float = 1,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while not event.is_set():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(
                "worker thread did not reach the expected boundary"
            )
        await asyncio.sleep(0.001)


async def _wait_for_task(
    task: asyncio.Task[None],
    *,
    timeout_seconds: float,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    while not task.done():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("asyncio task did not finish")
        await asyncio.sleep(0.001)
    await task


if __name__ == "__main__":
    unittest.main()
