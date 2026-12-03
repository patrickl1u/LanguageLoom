"""Request-scoped admission waiting budgets and safe progress reporting."""

from __future__ import annotations

import unittest

from anki_builder_app.anki_runtime.admission import AnkiAdmissionWaitBudget
from anki_builder_app.anki_runtime.errors import AnkiAdmissionTimeoutError


class _Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds


class AnkiAdmissionWaitBudgetTests(unittest.TestCase):
    def test_budget_is_shared_across_acquisitions_not_time_holding_a_session(self) -> None:
        clock = _Clock()
        progress = []
        budget = AnkiAdmissionWaitBudget(clock=clock, sleep=clock.sleep, progress=progress.append)
        with budget.waiting() as wait:
            self.assertEqual(wait.remaining_seconds(), 300)
            clock.value += 30
            wait.acquired()
        clock.value += 600
        with budget.waiting() as wait:
            self.assertEqual(wait.remaining_seconds(), 270)
            clock.value += 10
            wait.acquired()
        self.assertEqual(budget.remaining_seconds, 260)
        self.assertEqual([item.state for item in progress], ["waiting", "acquired", "waiting", "acquired"])
        self.assertEqual(progress[-1].waited_seconds, 40)

    def test_exhaustion_has_no_new_attempt_and_reports_cumulative_wait(self) -> None:
        clock = _Clock()
        progress = []
        budget = AnkiAdmissionWaitBudget(max_wait_seconds=2, clock=clock, sleep=clock.sleep, progress=progress.append)
        with self.assertRaises(AnkiAdmissionTimeoutError):
            with budget.waiting() as wait:
                wait.retry()
                wait.retry()
                wait.remaining_seconds()
        with self.assertRaises(AnkiAdmissionTimeoutError):
            with budget.waiting():
                self.fail("an exhausted budget cannot start another admission")
        self.assertEqual(budget.remaining_seconds, 0)
        self.assertEqual(progress[-1].state, "exhausted")
        self.assertEqual(progress[-1].waited_seconds, 2)

    def test_progress_failure_does_not_change_admission(self) -> None:
        def fail(_event: object) -> None:
            raise RuntimeError("private diagnostic must not be logged")

        budget = AnkiAdmissionWaitBudget(progress=fail)
        with self.assertLogs("anki_builder_app.anki_runtime.admission", level="WARNING") as logs:
            with budget.waiting() as wait:
                wait.acquired()
        self.assertNotIn("private diagnostic", " ".join(logs.output))

    def test_concurrent_budget_use_is_rejected_and_exception_charges_wait(self) -> None:
        clock = _Clock()
        budget = AnkiAdmissionWaitBudget(clock=clock, sleep=clock.sleep)
        with self.assertRaisesRegex(ValueError, "failed request"):
            with budget.waiting():
                with self.assertRaisesRegex(RuntimeError, "already in use"):
                    with budget.waiting():
                        self.fail("overlapping request budget use")
                clock.value += 7
                raise ValueError("failed request")
        self.assertEqual(budget.remaining_seconds, 293)

    def test_budget_rejects_invalid_limits(self) -> None:
        for value in (0, -1, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                AnkiAdmissionWaitBudget(max_wait_seconds=value)
