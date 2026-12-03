"""Independent application-lifecycle executor for durable audio refresh work."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
from typing import Protocol

LOGGER = logging.getLogger(__name__)


class AudioRefreshCycle(Protocol):
    def run_once(self) -> bool:
        """Process at most one durable work unit, returning whether work ran."""


class AudioRefreshBackgroundRunner:
    """Drain one dedicated worker without occupying interactive thread pools."""

    def __init__(
        self, worker: AudioRefreshCycle, *, enabled: bool, poll_interval_seconds: float = 5,
    ) -> None:
        self.worker = worker
        self.enabled = enabled
        self.poll_interval_seconds = max(0.1, poll_interval_seconds)
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._executor: ThreadPoolExecutor | None = None

    def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._stop = asyncio.Event()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio-refresh")
        self._task = asyncio.create_task(self._run(), name="audio-refresh")

    async def stop(self) -> None:
        task = self._task
        if task is None:
            return
        self._stop.set()
        current = asyncio.current_task()
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    if current is not None:
                        current.uncancel()
            await task
        finally:
            if self._executor is not None:
                self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None
            self._task = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            try:
                await loop.run_in_executor(self._executor, self.worker.run_once)
            except Exception as error:
                # Provider exceptions can contain card content or credentials.
                LOGGER.warning("Audio refresh cycle failed failure_type=%s", type(error).__name__)
            if not self._stop.is_set():
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval_seconds)
                except TimeoutError:
                    pass
