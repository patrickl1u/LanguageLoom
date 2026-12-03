"""Typed, content-limited diagnostics shared by sync owners."""

from enum import Enum

from .models import AnkiUserSyncFailure


def sync_failure(exc: Exception) -> AnkiUserSyncFailure:
    """Return stable queue diagnostics without discarding typed failures."""

    raw_code = getattr(exc, "code", None)
    if raw_code is None:
        raw_code = getattr(exc, "kind", None)
    error_code = raw_code.value if isinstance(raw_code, Enum) else str(raw_code or "")
    message = str(exc) or type(exc).__name__
    if error_code == "full_sync_required":
        message = (
            "AnkiWeb requires a full collection sync; normal sync cannot merge "
            "these collections. No full upload or automatic replacement was "
            "performed. If you changed accounts, reconnect through Anki Setup "
            "to prepare a separate profile. Otherwise, preserve unsynced changes "
            "before download-only recovery."
        )
    raw_retryable = getattr(exc, "retryable", True)
    retryable = raw_retryable if isinstance(raw_retryable, bool) else True
    return AnkiUserSyncFailure(
        message=message,
        error_code=error_code,
        error_type=type(exc).__name__,
        retryable=retryable,
    )
