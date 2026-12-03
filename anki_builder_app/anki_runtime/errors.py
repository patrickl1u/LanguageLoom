"""Typed failures returned by the serialized Anki runtime boundary."""

from __future__ import annotations

from .models import AnkiSyncErrorCode, AnkiSyncMode


class AnkiRuntimeError(RuntimeError):
    """Base error for runtime coordination failures."""


class AnkiBusyError(AnkiRuntimeError):
    """Raised for confirmed runtime contention or an in-flight session call."""


class AnkiAdmissionTimeoutError(AnkiBusyError):
    """A foreground request exhausted its budget before acquiring a session."""


class AnkiConflictError(AnkiRuntimeError):
    """Raised when persisted Anki state changed after a caller read it."""


class AnkiRuntimeUnavailableError(AnkiRuntimeError):
    """Raised when a runtime or gateway is unavailable."""


class AnkiSyncError(AnkiRuntimeError):
    """Typed terminal failure from one gateway-owned sync job."""

    def __init__(
        self,
        *,
        job_id: str,
        mode: AnkiSyncMode,
        code: AnkiSyncErrorCode,
        message: str,
        retryable: bool,
        runtime_quarantined: bool = False,
    ) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.mode = mode
        self.code = code
        self.retryable = retryable
        self.runtime_quarantined = runtime_quarantined
