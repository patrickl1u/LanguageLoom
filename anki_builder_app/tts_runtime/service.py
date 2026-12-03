"""Bounded execution service around one local IndexTTS model."""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator

from anki_builder_app.libs.tts.indextts import IndexTtsBackend
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority


class IndexTtsWorkerBusyError(TtsBusyError):
    """Raised when the worker's bounded queue cannot accept more work."""


class _BoundedExecutionLane:
    """Serialize one resource while retaining a bounded FIFO wait queue."""

    def __init__(self, *, max_pending: int) -> None:
        if max_pending < 0:
            raise ValueError("max_pending cannot be negative")
        self._max_pending = max_pending
        self._condition = threading.Condition(threading.RLock())
        self._active = False
        self._waiters: deque[object] = deque()

    @contextmanager
    def acquire(
        self, timeout_seconds: float, *, priority: TtsPriority = TtsPriority.INTERACTIVE,
    ) -> Iterator[None]:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        priority = TtsPriority(priority)
        token = object()
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            if self._active or self._waiters:
                if priority is TtsPriority.BACKGROUND:
                    raise IndexTtsWorkerBusyError(
                        "IndexTTS is busy; background synthesis was not admitted."
                    )
                if len(self._waiters) >= self._max_pending:
                    raise IndexTtsWorkerBusyError(
                        "IndexTTS worker queue is full; retry shortly."
                    )
                self._waiters.append(token)
                try:
                    while self._active or self._waiters[0] is not token:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise IndexTtsWorkerBusyError(
                                "IndexTTS worker queue wait timed out; retry shortly."
                            )
                        self._condition.wait(remaining)
                    self._waiters.popleft()
                except BaseException:
                    if token in self._waiters:
                        self._waiters.remove(token)
                        self._condition.notify_all()
                    raise
            self._active = True
        try:
            yield
        finally:
            with self._condition:
                self._active = False
                self._condition.notify_all()

    def state(self) -> tuple[bool, int]:
        """Return whether work is active and the current pending count."""

        with self._condition:
            return self._active, len(self._waiters)


class IndexTtsWorkerService:
    """Own one IndexTTS backend and serialize all model operations."""

    def __init__(
        self,
        *,
        engine: IndexTtsBackend,
        max_pending: int,
        queue_timeout_seconds: float,
        ffmpeg_path: str | None,
    ) -> None:
        if queue_timeout_seconds <= 0:
            raise ValueError("queue_timeout_seconds must be positive")
        self.engine = engine
        self.queue_timeout_seconds = queue_timeout_seconds
        self.ffmpeg_path = ffmpeg_path
        self._lane = _BoundedExecutionLane(max_pending=max_pending)
        self._model_state_lock = threading.Lock()
        self._model_state = "not_loaded"

    def health(self) -> dict[str, object]:
        """Return process health while allowing an in-progress model load."""

        active, pending = self._lane.state()
        with self._model_state_lock:
            model_state = self._model_state
        return {
            "status": "unhealthy" if model_state == "failed" else "ok",
            "model_state": model_state,
            "active": active,
            "pending": pending,
        }

    def readiness(self) -> dict[str, object]:
        """Return model readiness separately from process liveness."""

        active, pending = self._lane.state()
        with self._model_state_lock:
            model_state = self._model_state
        if model_state == "ready":
            try:
                still_ready = (
                    self.engine.load_model(edge_fallback_enabled=True) is not None
                )
            except Exception:
                still_ready = False
            if not still_ready:
                with self._model_state_lock:
                    self._model_state = "failed"
                    model_state = self._model_state
        return {
            "status": "ready" if model_state == "ready" else "not_ready",
            "model_state": model_state,
            "active": active,
            "pending": pending,
        }

    def load_model(self, *, edge_fallback_enabled: bool) -> bool:
        """Load the local model within the same lane used for inference."""

        with self._lane.acquire(self.queue_timeout_seconds):
            with self._model_state_lock:
                if self._model_state == "ready":
                    return True
                self._model_state = "loading"
            try:
                ready = (
                    self.engine.load_model(
                        edge_fallback_enabled=edge_fallback_enabled,
                    )
                    is not None
                )
            except Exception:
                with self._model_state_lock:
                    self._model_state = "failed"
                raise
            with self._model_state_lock:
                self._model_state = "ready" if ready else "failed"
            return ready

    def synthesize(
        self,
        text: str,
        *,
        log_prefix: str,
        pad_seconds: float,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
    ) -> bytes | None:
        """Return one MP3 or ``None`` when the engine is unavailable."""

        with self._lane.acquire(self.queue_timeout_seconds, priority=priority):
            with TemporaryDirectory(prefix="anki-builder-indextts-") as temp_dir:
                output_path = Path(temp_dir) / "output.mp3"
                succeeded = self.engine.synthesize_to_mp3(
                    text,
                    output_path,
                    ffmpeg_path=self.ffmpeg_path,
                    log_prefix=log_prefix,
                    pad_seconds=pad_seconds,
                    edge_fallback_enabled=edge_fallback_enabled,
                    emotion_vector=emotion_vector,
                )
                if not succeeded or not output_path.is_file():
                    ready = (
                        self.engine.load_model(
                            edge_fallback_enabled=edge_fallback_enabled,
                        )
                        is not None
                    )
                    if not ready:
                        with self._model_state_lock:
                            self._model_state = "failed"
                    return None
                with self._model_state_lock:
                    self._model_state = "ready"
                audio = output_path.read_bytes()
                return audio or None
