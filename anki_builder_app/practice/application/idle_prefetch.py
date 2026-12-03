"""Idle background prefetch loop for practice reading/audio passages."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from threading import Event

from anki_builder_app.practice.application.ports import PracticePassageCache

from .prefetch import PracticePassagePrefetcher, PassagePrefetchResult


@dataclass(frozen=True)
class IdlePrefetchSettings:
    """Configuration for idle passage prefetching."""

    enabled: bool
    user_id: int | None
    interval_seconds: int
    initial_delay_seconds: int
    ready_threshold: int
    card_limit: int
    passages_per_card: int
    generate_questions: bool


class PracticeIdlePrefetchLoop:
    """Run small passage prefetch batches while the bot is idle."""

    def __init__(
        self,
        settings: IdlePrefetchSettings,
        cache: PracticePassageCache,
        prefetcher: PracticePassagePrefetcher,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.prefetcher = prefetcher
        self._task: asyncio.Task | None = None
        self._worker: asyncio.Task[PassagePrefetchResult | None] | None = None
        self._stop_requested = Event()

    @property
    def configured(self) -> bool:
        """Return whether the idle prefetch loop has enough config to run."""
        return self.settings.enabled and self.settings.user_id is not None

    def start(self) -> None:
        """Start the background loop when enabled and configured."""
        if not self.configured or (self._worker is not None and not self._worker.done()):
            return
        if self._task is None or self._task.done():
            self._stop_requested.clear()
            self._task = asyncio.create_task(self._run(), name="practice-idle-prefetch")

    async def stop(self) -> None:
        """Stop new work and drain the thread, even if the loop was cancelled."""
        self._stop_requested.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                caller = asyncio.current_task()
                if caller is not None and caller.cancelling():
                    raise
        if self._worker is not None:
            await asyncio.shield(self._worker)

    async def tick(self) -> PassagePrefetchResult | None:
        """Prefetch a small batch if the ready cache is below threshold."""
        if not self.configured or self._stop_requested.is_set():
            return None
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(asyncio.to_thread(self._prefetch_batch))
        return await asyncio.shield(self._worker)

    def _prefetch_batch(self) -> PassagePrefetchResult | None:
        """Keep all synchronous batch work under one owned worker future."""
        assert self.settings.user_id is not None
        if self._stop_requested.is_set():
            return None
        ready_count = self.cache.ready_count_for_user(self.settings.user_id)
        if ready_count >= self.settings.ready_threshold or self._stop_requested.is_set():
            return None
        return self.prefetcher.prefetch_for_user(
            self.settings.user_id,
            card_limit=self.settings.card_limit,
            passages_per_card=self.settings.passages_per_card,
            generate_questions=self.settings.generate_questions,
            stop_requested=self._stop_requested.is_set,
        )

    async def _run(self) -> None:
        await asyncio.sleep(self.settings.initial_delay_seconds)
        while True:
            try:
                result = await self.tick()
                if result is not None:
                    print(
                        "Practice idle prefetch: "
                        f"scanned={result.scanned_cards} "
                        f"inserted={result.inserted_passages} "
                        f"questions={result.generated_questions} "
                        f"failures={result.question_failures} "
                        f"ready={result.ready_passages}",
                        flush=True,
                    )
            except Exception as exc:
                print(f"Practice idle prefetch failed: {exc}", flush=True)
            await asyncio.sleep(self.settings.interval_seconds)
