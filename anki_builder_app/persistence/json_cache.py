"""Locked in-memory JSON caches with atomic file replacement."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Generic, TypeVar

from .file_lock import InterprocessFileLock

CacheValue = TypeVar("CacheValue")


class LockedJsonCache(Generic[CacheValue]):
    """Own one normalized JSON object cache and serialize its updates."""

    def __init__(
        self,
        path: str | Path,
        *,
        normalize: Callable[[object], dict[str, CacheValue]],
        serialize: Callable[[Mapping[str, CacheValue]], object] | None = None,
    ) -> None:
        self.path = Path(path)
        self._normalize = normalize
        self._serialize = serialize
        self._entries: dict[str, CacheValue] | None = None
        self._file_version: tuple[int, int, int] | None = None
        self._lock = threading.RLock()
        self._process_lock = InterprocessFileLock(self.path)

    def lookup(self, key: str) -> tuple[bool, CacheValue | None]:
        """Return a defensive copy while preserving cached null values."""

        with self._lock:
            with self._process_lock:
                entries = self._load_locked()
                if key not in entries:
                    return False, None
                return True, deepcopy(entries[key])

    def put(self, key: str, value: CacheValue) -> None:
        """Publish one entry without exposing a partially updated cache."""

        with self._lock:
            with self._process_lock:
                candidate = deepcopy(self._load_locked())
                candidate[key] = deepcopy(value)
                self._publish_locked(candidate)

    def put_bounded(self, key: str, value: CacheValue, *, max_entries: int) -> None:
        """Refresh one entry and evict oldest entries under the existing lock."""

        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        with self._lock:
            with self._process_lock:
                candidate = deepcopy(self._load_locked())
                candidate.pop(key, None)
                candidate[key] = deepcopy(value)
                while len(candidate) > max_entries:
                    del candidate[next(iter(candidate))]
                self._publish_locked(candidate)

    def replace(self, entries: Mapping[str, CacheValue]) -> None:
        """Atomically replace every entry with defensive copies."""

        with self._lock:
            with self._process_lock:
                self._publish_locked(deepcopy(dict(entries)))

    def snapshot(self) -> dict[str, CacheValue]:
        """Return a defensive copy of the current normalized entries."""

        with self._lock:
            with self._process_lock:
                return deepcopy(self._load_locked())

    def _load_locked(self) -> dict[str, CacheValue]:
        version = _file_version(self.path)
        if (
            self._entries is not None
            and version == self._file_version
        ):
            return self._entries
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            value = {}
        self._entries = deepcopy(self._normalize(value))
        self._file_version = version
        return self._entries

    def _publish_locked(self, candidate: dict[str, CacheValue]) -> None:
        value = (
            self._serialize(deepcopy(candidate))
            if self._serialize is not None
            else deepcopy(candidate)
        )
        _write_json_atomic_unlocked(self.path, value)
        self._entries = candidate
        self._file_version = _file_version(self.path)


def write_json_atomic(path: str | Path, value: object) -> None:
    """Lock and atomically replace one formatted JSON file."""

    destination = Path(path)
    with InterprocessFileLock(destination):
        _write_json_atomic_unlocked(destination, value)


def _write_json_atomic_unlocked(path: str | Path, value: object) -> None:
    """Replace one JSON file while its caller owns the interprocess lock."""

    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        handle = os.fdopen(descriptor, "w", encoding="utf-8", newline="\n")
        descriptor = -1
        with handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, destination)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary_path.unlink(missing_ok=True)


def _file_version(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns
