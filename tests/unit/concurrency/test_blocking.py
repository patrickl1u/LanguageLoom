"""Tests for bounded blocking-provider execution."""

from __future__ import annotations

import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from unittest.mock import patch

from anki_builder_app.concurrency.blocking import (
    BlockingWorkBusyError,
    BoundedThreadPoolExecutor,
)


_TIMEOUT_SECONDS = 5.0


class BoundedThreadPoolExecutorTests(unittest.TestCase):
    def test_rejects_submission_beyond_active_and_pending_capacity(self) -> None:
        release = threading.Event()
        started = threading.Event()
        executor = BoundedThreadPoolExecutor(
            max_workers=1,
            max_pending=1,
            thread_name_prefix="bounded-test",
        )

        def blocked() -> None:
            started.set()
            if not release.wait(timeout=_TIMEOUT_SECONDS):
                raise TimeoutError("test did not release running work")

        try:
            first = executor.submit(blocked)
            self.assertTrue(started.wait(timeout=_TIMEOUT_SECONDS))
            second = executor.submit(lambda: None)
            with self.assertRaisesRegex(BlockingWorkBusyError, "capacity is full"):
                executor.submit(lambda: None)

            release.set()
            first.result(timeout=_TIMEOUT_SECONDS)
            second.result(timeout=_TIMEOUT_SECONDS)
        finally:
            release.set()
            executor.shutdown(wait=True, cancel_futures=True)

    def test_completion_releases_admission_permit_for_next_submission(self) -> None:
        release = threading.Event()
        started = threading.Event()
        callbacks_finished = threading.Event()
        executor = BoundedThreadPoolExecutor(
            max_workers=1,
            max_pending=0,
            thread_name_prefix="permit-reuse",
        )

        def blocked() -> str:
            started.set()
            if not release.wait(timeout=_TIMEOUT_SECONDS):
                raise TimeoutError("test did not release running work")
            return "first"

        def observe_callbacks_finished(_future: Future[str]) -> None:
            callbacks_finished.set()

        try:
            first = executor.submit(blocked)
            first.add_done_callback(observe_callbacks_finished)
            self.assertTrue(started.wait(timeout=_TIMEOUT_SECONDS))
            with self.assertRaises(BlockingWorkBusyError):
                executor.submit(lambda: "too-early")

            release.set()
            self.assertTrue(callbacks_finished.wait(timeout=_TIMEOUT_SECONDS))
            self.assertEqual(first.result(timeout=_TIMEOUT_SECONDS), "first")
            self.assertEqual(
                executor.submit(lambda: "second").result(
                    timeout=_TIMEOUT_SECONDS
                ),
                "second",
            )
        finally:
            release.set()
            executor.shutdown(wait=True, cancel_futures=True)

    def test_shutdown_cancels_queued_work_without_waiting_for_running_work(
        self,
    ) -> None:
        release = threading.Event()
        running_started = threading.Event()
        queued_started = threading.Event()
        executor = BoundedThreadPoolExecutor(
            max_workers=1,
            max_pending=1,
            thread_name_prefix="shutdown",
        )

        def running_work() -> str:
            running_started.set()
            if not release.wait(timeout=_TIMEOUT_SECONDS):
                raise TimeoutError("test did not release running work")
            return "finished"

        def queued_work() -> None:
            queued_started.set()

        try:
            running = executor.submit(running_work)
            self.assertTrue(running_started.wait(timeout=_TIMEOUT_SECONDS))
            queued = executor.submit(queued_work)

            executor.shutdown(wait=False, cancel_futures=True)

            self.assertFalse(running.cancelled())
            self.assertFalse(running.done())
            self.assertTrue(queued.cancelled())
            self.assertFalse(queued_started.is_set())
            release.set()
            self.assertEqual(
                running.result(timeout=_TIMEOUT_SECONDS),
                "finished",
            )
        finally:
            release.set()
            executor.shutdown(wait=True, cancel_futures=True)

    def test_validates_capacity(self) -> None:
        with self.assertRaises(ValueError):
            BoundedThreadPoolExecutor(
                max_workers=0,
                max_pending=1,
                thread_name_prefix="invalid",
            )
        with self.assertRaises(ValueError):
            BoundedThreadPoolExecutor(
                max_workers=1,
                max_pending=-1,
                thread_name_prefix="invalid",
            )

    def test_submit_failure_releases_admission_capacity(self) -> None:
        executor = BoundedThreadPoolExecutor(
            max_workers=1,
            max_pending=0,
            thread_name_prefix="submit-failure",
        )

        try:
            with patch.object(
                ThreadPoolExecutor,
                "submit",
                side_effect=RuntimeError("submit failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "submit failed"):
                    executor.submit(lambda: None)

            executor.submit(lambda: 42).result(timeout=_TIMEOUT_SECONDS)
        finally:
            executor.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    unittest.main()
