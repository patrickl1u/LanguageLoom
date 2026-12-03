"""Isolated dictionary entries with coalesced concurrent cache misses."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from copy import deepcopy
from threading import Lock
from typing import Any


class DictionaryEntryCache:
    """Share public fetches, never callers' mutable entries or failed fetches.

    Each source owns its cache, so a term cannot collide across languages or
    providers. Loading happens outside the lock: distinct words stay parallel.
    The loader must not recursively fetch the same key through this cache.
    """

    def __init__(self) -> None:
        self._entries: dict[str, Future[list[dict[str, Any]]]] = {}
        self._lock = Lock()

    def get(
        self,
        term: str,
        load: Callable[[], list[dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        with self._lock:
            pending = self._entries.get(term)
            owner = pending is None
            if pending is None:
                pending = Future()
                self._entries[term] = pending

        if owner:
            try:
                entries = deepcopy(load())
            except BaseException as exc:
                # Existing waiters receive this failure; later requests can
                # retry instead of caching a transport error as "not found".
                with self._lock:
                    del self._entries[term]
                pending.set_exception(exc)
                raise
            else:
                pending.set_result(entries)
        return deepcopy(pending.result())
