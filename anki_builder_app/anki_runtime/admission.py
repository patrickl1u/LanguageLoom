"""Explicit request-scoped waiting policy; never replay admitted Anki work."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import math
import threading
import time
from typing import Literal

from .errors import AnkiAdmissionTimeoutError


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AnkiAdmissionProgress:
    """Content-free progress; it is neither a queue position nor an ETA."""

    state: Literal["waiting", "acquired", "exhausted"]
    waited_seconds: float
    remaining_seconds: float


class AnkiAdmissionWaitBudget:
    """Share a finite admission allowance across one request's critical sections."""

    def __init__(
        self,
        *,
        max_wait_seconds: float = 300.0,
        retry_enabled: bool = True,
        progress: Callable[[AnkiAdmissionProgress], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not math.isfinite(max_wait_seconds) or max_wait_seconds <= 0:
            raise ValueError("admission wait budget must be positive and finite")
        self._limit = float(max_wait_seconds)
        self.retry_enabled = retry_enabled
        self._spent = 0.0
        self._progress = progress
        self._clock = clock
        self._sleep = sleep
        self._in_use = threading.Lock()

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self._limit - self._spent)

    @contextmanager
    def waiting(self) -> Iterator[AnkiAdmissionWait]:
        """Charge admission time only, excluding subsequent reads and writes."""

        if not self._in_use.acquire(blocking=False):
            raise RuntimeError("request admission budget is already in use")
        started = self._clock()
        wait = AnkiAdmissionWait(self, started, started + self.remaining_seconds)
        try:
            wait.remaining_seconds()
            wait.report("waiting")
            yield wait
        finally:
            self._spent = min(
                self._limit, self._spent + max(0.0, self._clock() - started)
            )
            self._in_use.release()


class AnkiAdmissionWait:
    """One admission sequence within a request's cumulative budget."""

    def __init__(
        self, budget: AnkiAdmissionWaitBudget, started: float, deadline: float
    ) -> None:
        self._budget = budget
        self._started = started
        self._deadline = deadline

    def remaining_seconds(self) -> float:
        remaining = self._deadline - self._budget._clock()
        if remaining <= 0:
            self.report("exhausted")
            raise AnkiAdmissionTimeoutError(
                "Anki access could not be acquired within the waiting limit. "
                "Please retry when Anki is available."
            )
        return remaining

    def retry(self) -> None:
        """Bound even unexpectedly early busy replies without a retry spin."""

        self._budget._sleep(min(1.0, self.remaining_seconds()))
        self.report("waiting")

    def acquired(self) -> None:
        self.report("acquired")

    def request_deadline(self, queue_seconds: float, handoff_seconds: float) -> float:
        """Bound one HTTP call while leaving time for profile-load handoff."""

        return min(self._deadline, self._budget._clock() + queue_seconds) + handoff_seconds

    def report(self, state: Literal["waiting", "acquired", "exhausted"]) -> None:
        if self._budget._progress is None:
            return
        spent = min(
            self._budget._limit,
            self._budget._spent
            + max(0.0, self._budget._clock() - self._started),
        )
        try:
            self._budget._progress(
                AnkiAdmissionProgress(state, spent, self._budget._limit - spent)
            )
        except Exception as exc:
            # Reporting must not turn an acquired session into abandoned work.
            logger.warning("Anki admission progress delivery failed type=%s", type(exc).__name__)
