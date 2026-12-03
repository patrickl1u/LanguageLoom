"""Fair asynchronous admission in front of bounded blocking workers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass
import logging
from time import monotonic
from typing import Any, TypeVar

from .blocking import BlockingWorkBusyError, BoundedThreadPoolExecutor
from .config import FairWorkConfig

T = TypeVar("T")
logger = logging.getLogger(__name__)


@dataclass
class _UserCapacity:
    semaphore: asyncio.Semaphore
    callers: int = 0


class FairWorkExecutor:
    """Bounded workers with per-user admission before a thread is occupied."""

    def __init__(
        self,
        config: FairWorkConfig,
        *,
        lane_name: str,
        busy_message: str,
    ) -> None:
        self._config = config
        self._lane_name = lane_name
        self._busy_message = busy_message
        self._executor = BoundedThreadPoolExecutor(
            max_workers=config.max_workers,
            max_pending=0,
            thread_name_prefix=f"anki-builder-{lane_name}",
        )
        self._workers = asyncio.Semaphore(config.max_workers)
        self._users: dict[int | None, _UserCapacity] = {}
        self._admitted = 0
        self._closed = False
        self._idle = asyncio.Event()
        self._idle.set()

    async def run(
        self,
        user_id: int | None,
        function: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Admit fairly, then run one synchronous callable in this lane."""

        if self._closed:
            raise RuntimeError(f"{self._lane_name} executor is closed")
        permits = self._users.get(user_id)
        if permits is None:
            permits = _UserCapacity(
                asyncio.Semaphore(self._config.max_per_user)
            )
        per_user_capacity = (
            self._config.max_per_user
            + self._config.max_pending_per_user
        )
        global_capacity = self._config.max_workers + self._config.max_pending
        if permits.callers >= per_user_capacity or self._admitted >= global_capacity:
            raise BlockingWorkBusyError(self._busy_message)

        self._users[user_id] = permits
        permits.callers += 1
        self._admitted += 1
        self._idle.clear()
        queued_at = monotonic()
        try:
            # Waiting happens on the event loop. No thread is spent waiting for
            # either the user's turn or a global worker.
            async with permits.semaphore, self._workers:
                if self._closed:
                    raise RuntimeError(f"{self._lane_name} executor is closed")
                started_at = monotonic()
                context = copy_context()
                future = asyncio.wrap_future(
                    self._executor.submit(context.run, function, *args, **kwargs)
                )
                cancelled = False
                outcome = "failed"
                try:
                    while True:
                        try:
                            result = await asyncio.shield(future)
                            break
                        except asyncio.CancelledError:
                            if future.done():
                                raise
                            cancelled = True
                    if cancelled:
                        raise asyncio.CancelledError
                    outcome = "completed"
                    return result
                finally:
                    logger.info(
                        "%s work completed queue_seconds=%.3f "
                        "execution_seconds=%.3f outcome=%s",
                        self._lane_name,
                        started_at - queued_at,
                        monotonic() - started_at,
                        "cancelled" if cancelled else outcome,
                    )
        finally:
            permits.callers -= 1
            if not permits.callers:
                self._users.pop(user_id, None)
            self._admitted -= 1
            if not self._admitted:
                self._idle.set()

    async def aclose(self) -> None:
        """Reject new work and drain admitted calls before closing threads."""

        self._closed = True
        await self._idle.wait()
        self.close()

    def close(self) -> None:
        """Close thread resources after the event-loop owner has drained work."""

        self._closed = True
        self._executor.shutdown(wait=True, cancel_futures=True)
