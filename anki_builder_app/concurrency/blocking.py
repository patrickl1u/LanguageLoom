"""Bounded executor for synchronous provider work offloaded by async adapters."""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, TypeVar

T = TypeVar("T")


class BlockingWorkBusyError(RuntimeError):
    """Raised when active and pending blocking-work capacity is exhausted."""


class BoundedThreadPoolExecutor(ThreadPoolExecutor):
    """Thread pool with non-blocking admission and a bounded pending queue."""

    def __init__(
        self,
        *,
        max_workers: int,
        max_pending: int,
        thread_name_prefix: str,
    ) -> None:
        if max_workers <= 0:
            raise ValueError("max_workers must be positive")
        if max_pending < 0:
            raise ValueError("max_pending cannot be negative")
        super().__init__(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._admission = threading.BoundedSemaphore(max_workers + max_pending)

    def submit(
        self,
        fn: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Future[T]:
        """Submit work or fail immediately when bounded capacity is exhausted."""

        if not self._admission.acquire(blocking=False):
            raise BlockingWorkBusyError(
                "Blocking provider capacity is full; retry shortly."
            )
        try:
            future = super().submit(fn, *args, **kwargs)
        except BaseException:
            self._admission.release()
            raise
        future.add_done_callback(self._release_admission)
        return future

    def _release_admission(self, _future: Future[Any]) -> None:
        self._admission.release()
