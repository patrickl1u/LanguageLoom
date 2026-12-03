"""Bounded process-local admission for serial Auto-Split inference."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from enum import StrEnum
from threading import Event, Lock
from typing import TypeVar, cast


class AutoSplitWorkBusyError(RuntimeError):
    """Raised when the bounded inference queue cannot admit a family."""


class AutoSplitWorkDeadlineError(TimeoutError):
    """Raised when queue wait or active execution exceeds its deadline."""


class AutoSplitWorkCancelledError(RuntimeError):
    """Raised when shutdown cancels a read-only queued proposal."""


class AutoSplitWorkState(StrEnum):
    """Privacy-safe state emitted to presentation and metrics adapters."""

    QUEUED = "queued"
    RUNNING = "running"
    BUSY = "busy"


@dataclass(frozen=True, slots=True)
class AutoSplitWorkProgress:
    """Content-free admission progress for one proposal family."""

    state: AutoSplitWorkState
    position: int = 0
    estimated_wait_seconds: int = 0


_T = TypeVar("_T")


@dataclass(slots=True)
class _WorkItem:
    key: str
    requester_key: str
    queue_deadline_monotonic: float
    operation: Callable[[float], object]
    future: Future[object]
    ready: Event
    progress_callbacks: list[Callable[[AutoSplitWorkProgress], None]]


class BoundedAutoSplitWorkCoordinator:
    """Run one family, queue bounded families, and coalesce matching keys."""

    def __init__(self, *, max_pending: int, estimated_family_seconds: int = 50) -> None:
        if max_pending < 0:
            raise ValueError("Auto-Split max_pending cannot be negative")
        if estimated_family_seconds < 1:
            raise ValueError("estimated family duration must be positive")
        self.max_pending = max_pending
        self.estimated_family_seconds = estimated_family_seconds
        self._lock = Lock()
        self._active: _WorkItem | None = None
        self._pending: deque[_WorkItem] = deque()
        self._closed = False

    def run(
        self,
        key: str,
        operation: Callable[[float], _T],
        *,
        requester_key: str,
        queue_deadline_monotonic: float,
        execution_timeout_seconds: float,
        progress: Callable[[AutoSplitWorkProgress], None] | None = None,
    ) -> _T:
        if not key or not requester_key:
            raise ValueError("Auto-Split work and requester keys are required")
        if execution_timeout_seconds <= 0:
            raise ValueError("Auto-Split execution timeout must be positive")
        owner = False
        active_now = False
        initial_progress: AutoSplitWorkProgress | None = None
        busy = False
        with self._lock:
            if self._closed:
                raise AutoSplitWorkCancelledError("Auto-Split coordinator is closed")
            matching = self._matching_item(key)
            if matching is not None:
                item = matching
                if progress is not None:
                    item.progress_callbacks.append(progress)
                    if self._active is item:
                        initial_progress = AutoSplitWorkProgress(
                            AutoSplitWorkState.RUNNING
                        )
                    else:
                        position = next(
                            index
                            for index, candidate in enumerate(self._pending, start=1)
                            if candidate is item
                        )
                        initial_progress = AutoSplitWorkProgress(
                            AutoSplitWorkState.QUEUED,
                            position=position,
                            estimated_wait_seconds=(
                                position * self.estimated_family_seconds
                            ),
                        )
            elif self._active is None:
                item = self._new_item(
                    key,
                    requester_key,
                    queue_deadline_monotonic,
                    operation,
                    progress,
                )
                self._active = item
                item.ready.set()
                owner = True
                active_now = True
            else:
                if (
                    self._requester_has_work(requester_key)
                    or len(self._pending) >= self.max_pending
                ):
                    busy = True
                    initial_progress = AutoSplitWorkProgress(
                        AutoSplitWorkState.BUSY
                    )
                else:
                    item = self._new_item(
                        key,
                        requester_key,
                        queue_deadline_monotonic,
                        operation,
                        progress,
                    )
                    self._pending.append(item)
                    owner = True
                    position = len(self._pending)
                    initial_progress = AutoSplitWorkProgress(
                        AutoSplitWorkState.QUEUED,
                        position=position,
                        estimated_wait_seconds=(
                            position * self.estimated_family_seconds
                        ),
                    )

        self._emit(progress, initial_progress)
        if busy:
            raise AutoSplitWorkBusyError("Auto-Split provider queue is full")

        if not owner:
            return cast(
                _T,
                self._wait_for_result(item, queue_deadline_monotonic),
            )
        if not active_now:
            remaining = queue_deadline_monotonic - time.monotonic()
            if remaining <= 0 or not item.ready.wait(max(0.0, remaining)):
                self._expire_pending(item)
                raise AutoSplitWorkDeadlineError("Auto-Split queue wait expired")
            if item.future.done():
                return cast(
                    _T,
                    self._wait_for_result(item, time.monotonic() + 0.001),
                )
        self._emit_item(item, AutoSplitWorkProgress(AutoSplitWorkState.RUNNING))
        execution_deadline = time.monotonic() + execution_timeout_seconds
        try:
            result = operation(execution_deadline)
        except BaseException as exc:
            item.future.set_exception(exc)
            raise
        else:
            item.future.set_result(result)
            return result
        finally:
            self._release(item)

    def close(self) -> None:
        """Cancel pending read-only proposals without touching active work."""

        with self._lock:
            self._closed = True
            pending = tuple(self._pending)
            self._pending.clear()
        for item in pending:
            item.future.set_exception(
                AutoSplitWorkCancelledError("Auto-Split coordinator stopped")
            )
            item.ready.set()

    @staticmethod
    def _new_item(
        key: str,
        requester_key: str,
        queue_deadline_monotonic: float,
        operation: Callable[[float], _T],
        progress: Callable[[AutoSplitWorkProgress], None] | None,
    ) -> _WorkItem:
        return _WorkItem(
            key=key,
            requester_key=requester_key,
            queue_deadline_monotonic=queue_deadline_monotonic,
            operation=cast(Callable[[float], object], operation),
            future=Future(),
            ready=Event(),
            progress_callbacks=[] if progress is None else [progress],
        )

    def _matching_item(self, key: str) -> _WorkItem | None:
        if self._active is not None and self._active.key == key:
            return self._active
        return next((item for item in self._pending if item.key == key), None)

    def _requester_has_work(self, requester_key: str) -> bool:
        return (
            self._active is not None
            and self._active.requester_key == requester_key
        ) or any(item.requester_key == requester_key for item in self._pending)

    @staticmethod
    def _wait_for_result(
        item: _WorkItem,
        deadline_monotonic: float,
    ) -> object:
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise AutoSplitWorkDeadlineError("Auto-Split wait deadline exceeded")
        try:
            value = item.future.result(timeout=remaining)
        except FutureTimeoutError as exc:
            raise AutoSplitWorkDeadlineError(
                "Auto-Split wait deadline exceeded"
            ) from exc
        return value

    def _expire_pending(self, item: _WorkItem) -> None:
        with self._lock:
            try:
                self._pending.remove(item)
            except ValueError:
                if self._active is not item:
                    return
                # The predecessor promoted this item at the exact wait
                # deadline. This caller is its only possible executor, so
                # expire it and advance the lane instead of stranding active.
                self._active = None
            if not item.future.done():
                item.future.set_exception(
                    AutoSplitWorkDeadlineError("Auto-Split queue wait expired")
                )
            self._promote_next_locked(time.monotonic())

    def _release(self, item: _WorkItem) -> None:
        with self._lock:
            if self._active is not item:
                return
            self._active = None
            self._promote_next_locked(time.monotonic())

    def _promote_next_locked(self, now: float) -> None:
        while self._pending:
            candidate = self._pending.popleft()
            if candidate.queue_deadline_monotonic <= now:
                if not candidate.future.done():
                    candidate.future.set_exception(
                        AutoSplitWorkDeadlineError("Auto-Split queue wait expired")
                    )
                candidate.ready.set()
                continue
            self._active = candidate
            candidate.ready.set()
            break

    def _emit_item(
        self,
        item: _WorkItem,
        progress: AutoSplitWorkProgress,
    ) -> None:
        with self._lock:
            callbacks = tuple(item.progress_callbacks)
        for callback in callbacks:
            self._emit(callback, progress)

    @staticmethod
    def _emit(
        sink: Callable[[AutoSplitWorkProgress], None] | None,
        progress: AutoSplitWorkProgress | None,
    ) -> None:
        if sink is not None and progress is not None:
            try:
                sink(progress)
            except Exception:
                # Progress is advisory and must never change proposal outcome.
                return
