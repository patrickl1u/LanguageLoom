from __future__ import annotations

import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from anki_builder_app.content.auto_split.execution import (
    AutoSplitWorkBusyError,
    AutoSplitWorkDeadlineError,
    AutoSplitWorkProgress,
    AutoSplitWorkState,
    BoundedAutoSplitWorkCoordinator,
)


def _run(
    coordinator: BoundedAutoSplitWorkCoordinator,
    key: str,
    operation,
    *,
    requester: str,
    timeout: float = 5.0,
    progress=None,
):
    return coordinator.run(
        key,
        operation,
        requester_key=requester,
        queue_deadline_monotonic=time.monotonic() + timeout,
        execution_timeout_seconds=1.0,
        progress=progress,
    )


class _FalseAfterSetEvent:
    def __init__(self, predecessor_release: threading.Event) -> None:
        self._event = threading.Event()
        self._predecessor_release = predecessor_release

    def set(self) -> None:
        self._event.set()

    def wait(self, timeout: float | None = None) -> bool:
        self._predecessor_release.set()
        if not self._event.wait(timeout):
            raise AssertionError("test predecessor did not promote queued work")
        return False


class BoundedAutoSplitWorkCoordinatorTests(unittest.TestCase):
    def test_same_key_waiters_share_one_owner_result(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=2)
        entered = threading.Event()
        release = threading.Event()
        calls = 0

        def operation(deadline: float) -> str:
            nonlocal calls
            self.assertGreater(deadline, time.monotonic())
            calls += 1
            entered.set()
            self.assertTrue(release.wait(2))
            return "result"

        with ThreadPoolExecutor(max_workers=2) as executor:
            owner = executor.submit(
                _run,
                coordinator,
                "same",
                operation,
                requester="user-1",
            )
            self.assertTrue(entered.wait(2))
            waiter = executor.submit(
                _run,
                coordinator,
                "same",
                lambda _deadline: "must-not-run",
                requester="user-1",
            )
            release.set()
            self.assertEqual(owner.result(2), "result")
            self.assertEqual(waiter.result(2), "result")
        self.assertEqual(calls, 1)

    def test_same_key_waiter_receives_current_and_running_progress(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=2)
        entered = threading.Event()
        release = threading.Event()
        progress_seen = threading.Event()
        progress: list[AutoSplitWorkProgress] = []

        def observe_progress(value: AutoSplitWorkProgress) -> None:
            progress.append(value)
            progress_seen.set()

        def operation(_deadline: float) -> str:
            entered.set()
            self.assertTrue(release.wait(2))
            return "result"

        with ThreadPoolExecutor(max_workers=2) as executor:
            owner = executor.submit(
                _run,
                coordinator,
                "same",
                operation,
                requester="user-1",
            )
            self.assertTrue(entered.wait(2))
            waiter = executor.submit(
                _run,
                coordinator,
                "same",
                lambda _deadline: "must-not-run",
                requester="user-1",
                progress=observe_progress,
            )
            self.assertTrue(progress_seen.wait(2))
            self.assertEqual(progress[0].state, AutoSplitWorkState.RUNNING)
            release.set()
            self.assertEqual(owner.result(2), "result")
            self.assertEqual(waiter.result(2), "result")

    def test_two_pending_families_run_fifo_and_third_is_busy(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(
            max_pending=2,
            estimated_family_seconds=50,
        )
        entered = [threading.Event() for _ in range(3)]
        releases = [threading.Event() for _ in range(3)]
        order: list[int] = []
        progress: list[AutoSplitWorkProgress] = []
        second_queued = threading.Event()
        third_queued = threading.Event()

        def second_progress(value: AutoSplitWorkProgress) -> None:
            progress.append(value)
            if value.state is AutoSplitWorkState.QUEUED:
                second_queued.set()

        def third_progress(value: AutoSplitWorkProgress) -> None:
            if value.state is AutoSplitWorkState.QUEUED:
                third_queued.set()

        def operation(index: int):
            def run(deadline: float) -> int:
                self.assertGreater(deadline, time.monotonic())
                order.append(index)
                entered[index].set()
                self.assertTrue(releases[index].wait(2))
                return index

            return run

        with ThreadPoolExecutor(max_workers=3) as executor:
            first = executor.submit(
                _run,
                coordinator,
                "one",
                operation(0),
                requester="user-1",
            )
            self.assertTrue(entered[0].wait(2))
            second = executor.submit(
                _run,
                coordinator,
                "two",
                operation(1),
                requester="user-2",
                progress=second_progress,
            )
            self.assertTrue(second_queued.wait(2))
            third = executor.submit(
                _run,
                coordinator,
                "three",
                operation(2),
                requester="user-3",
                progress=third_progress,
            )
            self.assertTrue(third_queued.wait(2))
            with self.assertRaises(AutoSplitWorkBusyError):
                _run(
                    coordinator,
                    "four",
                    lambda _deadline: 4,
                    requester="user-4",
                )
            releases[0].set()
            self.assertTrue(entered[1].wait(2))
            releases[1].set()
            self.assertTrue(entered[2].wait(2))
            releases[2].set()
            self.assertEqual([first.result(2), second.result(2), third.result(2)], [0, 1, 2])
        self.assertEqual(order, [0, 1, 2])
        self.assertEqual(progress[0].state, AutoSplitWorkState.QUEUED)
        self.assertEqual(progress[0].position, 1)
        self.assertEqual(progress[0].estimated_wait_seconds, 50)
        self.assertEqual(progress[-1].state, AutoSplitWorkState.RUNNING)

    def test_one_requester_cannot_occupy_multiple_distinct_slots(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=2)
        entered = threading.Event()
        release = threading.Event()

        def active(_deadline: float) -> str:
            entered.set()
            self.assertTrue(release.wait(2))
            return "done"

        with ThreadPoolExecutor(max_workers=1) as executor:
            owner = executor.submit(
                _run,
                coordinator,
                "one",
                active,
                requester="same-user",
            )
            self.assertTrue(entered.wait(2))
            with self.assertRaises(AutoSplitWorkBusyError):
                _run(
                    coordinator,
                    "two",
                    lambda _deadline: "other",
                    requester="same-user",
                )
            release.set()
            self.assertEqual(owner.result(2), "done")

    def test_queue_deadline_expires_without_running_operation(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=1)
        entered = threading.Event()
        release = threading.Event()
        queued_called = False

        def active(_deadline: float) -> str:
            entered.set()
            self.assertTrue(release.wait(2))
            return "done"

        def queued(_deadline: float) -> str:
            nonlocal queued_called
            queued_called = True
            return "unexpected"

        with ThreadPoolExecutor(max_workers=2) as executor:
            owner = executor.submit(
                _run,
                coordinator,
                "one",
                active,
                requester="user-1",
            )
            self.assertTrue(entered.wait(2))
            waiter = executor.submit(
                _run,
                coordinator,
                "two",
                queued,
                requester="user-2",
                timeout=0.01,
            )
            with self.assertRaises(AutoSplitWorkDeadlineError):
                waiter.result(2)
            release.set()
            self.assertEqual(owner.result(2), "done")
        self.assertFalse(queued_called)

    def test_deadline_handoff_does_not_strand_the_active_lane(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=1)
        entered = threading.Event()
        release = threading.Event()
        first_ready = threading.Event()
        deadline_ready = _FalseAfterSetEvent(release)

        def active(_deadline: float) -> str:
            entered.set()
            self.assertTrue(release.wait(2))
            return "done"

        with mock.patch(
            "anki_builder_app.content.auto_split.execution.Event",
            side_effect=(first_ready, deadline_ready),
        ), ThreadPoolExecutor(max_workers=2) as executor:
            owner = executor.submit(
                _run,
                coordinator,
                "one",
                active,
                requester="user-1",
            )
            self.assertTrue(entered.wait(2))
            waiter = executor.submit(
                _run,
                coordinator,
                "two",
                lambda _deadline: "must-not-run",
                requester="user-2",
            )
            with self.assertRaises(AutoSplitWorkDeadlineError):
                waiter.result(2)
            self.assertEqual(owner.result(2), "done")

        self.assertEqual(
            _run(
                coordinator,
                "three",
                lambda _deadline: "reused",
                requester="user-3",
            ),
            "reused",
        )

    def test_owner_exception_reaches_waiter_and_lane_is_reusable(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=2)
        with self.assertRaisesRegex(RuntimeError, "failed"):
            _run(
                coordinator,
                "one",
                lambda _deadline: (_ for _ in ()).throw(RuntimeError("failed")),
                requester="user-1",
            )
        self.assertEqual(
            _run(
                coordinator,
                "two",
                lambda _deadline: "next",
                requester="user-2",
            ),
            "next",
        )

    def test_advisory_progress_failure_does_not_change_the_result(self) -> None:
        coordinator = BoundedAutoSplitWorkCoordinator(max_pending=1)

        self.assertEqual(
            _run(
                coordinator,
                "one",
                lambda _deadline: "result",
                requester="user-1",
                progress=lambda _value: (_ for _ in ()).throw(
                    RuntimeError("presentation unavailable")
                ),
            ),
            "result",
        )


if __name__ == "__main__":
    unittest.main()
