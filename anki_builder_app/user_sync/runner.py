"""Application-lifecycle runner for the user sync queue."""

from __future__ import annotations

import asyncio
import logging

from .worker import AnkiUserSyncWorkerService

logger = logging.getLogger(__name__)
SYNC_QUEUE_DRAIN_BATCH_SIZE = 1


class AnkiUserSyncQueueBackgroundRunner:
    """Poll the user sync queue while the application is running."""

    def __init__(
        self,
        *,
        worker: AnkiUserSyncWorkerService,
        enabled: bool,
        poll_interval_seconds: int,
        max_concurrent_runtimes: int = 1,
    ) -> None:
        self.worker = worker
        self.enabled = enabled
        self.poll_interval_seconds = max(1, int(poll_interval_seconds))
        self.max_concurrent_runtimes = max(
            1,
            int(max_concurrent_runtimes),
        )
        self._task: asyncio.Task[None] | None = None
        self._stop_requested: asyncio.Event | None = None

    def start(self) -> None:
        """Start the background worker when enabled."""

        if not self.enabled or self._task is not None:
            return
        self._stop_requested = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(self._stop_requested),
            name="anki-user-sync-queue",
        )

    async def stop(self) -> None:
        """Stop the background worker."""

        task = self._task
        if task is None:
            return

        stop_requested = self._stop_requested
        if stop_requested is not None:
            stop_requested.set()
        current_task = asyncio.current_task()
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    # Finish in-flight work before application dependencies close.
                    if current_task is not None:
                        current_task.uncancel()
                    continue
            await task
        finally:
            if self._task is task:
                self._task = None
                self._stop_requested = None

    async def _run(self, stop_requested: asyncio.Event) -> None:
        await asyncio.gather(
            *(
                self._run_lane(stop_requested, lane_index=lane_index)
                for lane_index in range(self.max_concurrent_runtimes)
            )
        )

    async def _run_lane(
        self,
        stop_requested: asyncio.Event,
        *,
        lane_index: int,
    ) -> None:
        """Poll one independent slot; queue claims enforce runtime ownership."""

        while not stop_requested.is_set():
            try:
                processed = await asyncio.to_thread(
                    self.worker.run_once,
                    max_jobs=SYNC_QUEUE_DRAIN_BATCH_SIZE,
                )
            except Exception:
                logger.exception(
                    "Anki user sync queue worker cycle failed",
                    extra={"sync_dispatch_lane": lane_index},
                )
                processed = ()

            if stop_requested.is_set():
                return
            if processed:
                await asyncio.sleep(0)
                continue
            try:
                await asyncio.wait_for(
                    stop_requested.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                pass
