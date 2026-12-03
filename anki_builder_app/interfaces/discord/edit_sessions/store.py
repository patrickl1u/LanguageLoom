"""Bounded thread-safe storage shared by Discord edit transitions."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from threading import RLock
from time import monotonic
from uuid import uuid4

from .models import EditSessionId, EditSessionNotFound, SessionRecord


class EditSessionStore:
    """Own retention, capacity, identifiers, and one lock for all transitions."""

    def __init__(
        self,
        *,
        retention_seconds: float = 86_400,
        max_sessions: int = 4_096,
        clock: Callable[[], float] = monotonic,
        id_factory: Callable[[], str] = lambda: uuid4().hex,
    ) -> None:
        if retention_seconds <= 0:
            raise ValueError("retention_seconds must be positive")
        if max_sessions <= 0:
            raise ValueError("max_sessions must be positive")
        self.retention_seconds = retention_seconds
        self.max_sessions = max_sessions
        self.clock = clock
        self.id_factory = id_factory
        self.records: dict[EditSessionId, SessionRecord] = {}
        self.lock = RLock()

    @contextmanager
    def transaction(self) -> Iterator[EditSessionStore]:
        """Hold the shared lock for one complete session transition."""

        with self.lock:
            yield self

    def new_session_id(self) -> EditSessionId:
        """Return one non-empty identifier while the transaction lock is held."""

        while True:
            value = self.id_factory().strip()
            if not value:
                raise ValueError("id_factory returned an empty edit session id")
            session_id = EditSessionId(value)
            if session_id not in self.records:
                return session_id

    def get_touched(self, session_id: EditSessionId) -> SessionRecord:
        """Return and touch one record while the transaction lock is held."""

        now = self.clock()
        self.prune(now)
        try:
            session = self.records[session_id]
        except KeyError as exc:
            raise EditSessionNotFound(str(session_id)) from exc
        touched = replace(session, accessed_at=now)
        self.records[session_id] = touched
        return touched

    def insert(self, record: SessionRecord) -> None:
        """Insert a record and enforce capacity while locked."""

        self.records[record.session_id] = record
        self.enforce_capacity()

    def prune(self, now: float) -> None:
        expired = [
            session_id
            for session_id, session in self.records.items()
            if now - session.accessed_at >= self.retention_seconds
        ]
        for session_id in expired:
            del self.records[session_id]

    def enforce_capacity(self) -> None:
        overflow = len(self.records) - self.max_sessions
        if overflow <= 0:
            return
        oldest = sorted(
            self.records.values(),
            key=lambda session: (session.accessed_at, session.created_at),
        )[:overflow]
        for session in oldest:
            del self.records[session.session_id]

    def __len__(self) -> int:
        with self.lock:
            self.prune(self.clock())
            return len(self.records)
