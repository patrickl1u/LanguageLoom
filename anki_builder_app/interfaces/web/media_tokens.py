"""Application-scoped opaque tokens for web media responses."""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Callable, Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class AnkiMediaReference:
    profile_id: str
    filename: str


@dataclass(frozen=True)
class _TokenEntry(Generic[T]):
    value: T
    created_at: float


class WebMediaTokenRepository:
    """Store bounded, expiring media references behind opaque browser tokens."""

    def __init__(
        self,
        *,
        max_entries: int = 512,
        max_age_seconds: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        self._max_entries = max_entries
        self._max_age_seconds = max_age_seconds
        self._clock = clock
        self._preview_media: OrderedDict[str, _TokenEntry[Path]] = OrderedDict()
        self._anki_media: OrderedDict[str, _TokenEntry[AnkiMediaReference]] = OrderedDict()
        self._lock = RLock()

    def register_preview(self, path: Path) -> str:
        return self._register(self._preview_media, path)

    def preview_path(self, token: str) -> Path | None:
        return self._resolve(self._preview_media, token)

    def register_anki(self, profile_id: str, filename: str) -> str:
        return self._register(
            self._anki_media,
            AnkiMediaReference(profile_id=profile_id, filename=filename),
        )

    def anki_reference(self, token: str) -> AnkiMediaReference | None:
        return self._resolve(self._anki_media, token)

    def _register(self, entries: OrderedDict[str, _TokenEntry[T]], value: T) -> str:
        with self._lock:
            now = self._clock()
            self._prune(entries, now)
            while len(entries) >= self._max_entries:
                entries.popitem(last=False)
            token = secrets.token_urlsafe(24)
            while token in entries:
                token = secrets.token_urlsafe(24)
            entries[token] = _TokenEntry(value=value, created_at=now)
            return token

    def _resolve(self, entries: OrderedDict[str, _TokenEntry[T]], token: str) -> T | None:
        with self._lock:
            self._prune(entries, self._clock())
            entry = entries.get(token)
            return entry.value if entry is not None else None

    def _prune(self, entries: OrderedDict[str, _TokenEntry[T]], now: float) -> None:
        oldest_allowed = now - self._max_age_seconds
        while entries:
            _token, entry = next(iter(entries.items()))
            if entry.created_at >= oldest_allowed:
                break
            entries.popitem(last=False)
