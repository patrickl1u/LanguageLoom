"""Deterministic fixtures shared across test owners."""

from __future__ import annotations

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)


def _failure(status_code: int) -> ExternalCallError:
    return ExternalCallError(
        provider_id="anki_runtime_gateway",
        operation="request",
        kind=ExternalCallFailureKind.REJECTED,
        message="failed",
        retryable=status_code >= 500,
        status_code=status_code,
    )
