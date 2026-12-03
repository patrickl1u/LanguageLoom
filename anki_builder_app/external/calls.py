"""Shared timeout and failure contracts for calls to external providers."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum


class ExternalCallFailureKind(str, Enum):
    """Stable categories used to route and diagnose provider failures."""

    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"
    INVALID_RESPONSE = "invalid_response"
    TRANSPORT = "transport"


class ExternalCallFailureCode(str, Enum):
    """Stable machine-readable reasons within a failure category."""

    TLS_VERIFICATION_FAILED = "tls_verification_failed"


class ExternalCallError(RuntimeError):
    """Typed failure raised at an external provider boundary."""

    def __init__(
        self,
        *,
        provider_id: str,
        operation: str,
        kind: ExternalCallFailureKind,
        message: str,
        retryable: bool,
        status_code: int | None = None,
        failure_code: ExternalCallFailureCode | None = None,
    ) -> None:
        if not provider_id.strip() or not operation.strip():
            raise ValueError("provider_id and operation are required")
        if failure_code is ExternalCallFailureCode.TLS_VERIFICATION_FAILED and (
            kind is not ExternalCallFailureKind.TRANSPORT or retryable
        ):
            raise ValueError(
                "TLS verification failures must be non-retryable transport failures"
            )
        super().__init__(message)
        self.provider_id = provider_id
        self.operation = operation
        self.kind = kind
        self.retryable = retryable
        self.status_code = status_code
        self.failure_code = failure_code


def resolve_external_call_timeout(
    configured_timeout_seconds: float,
    *,
    provider_id: str,
    operation: str,
    deadline_monotonic: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> float:
    """Return a validated timeout capped by an optional caller deadline."""

    if not provider_id.strip() or not operation.strip():
        raise ValueError("provider_id and operation are required")
    timeout = float(configured_timeout_seconds)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("configured_timeout_seconds must be positive and finite")
    if deadline_monotonic is None:
        return timeout

    deadline = float(deadline_monotonic)
    if not math.isfinite(deadline):
        raise ValueError("deadline_monotonic must be finite")
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ExternalCallError(
            provider_id=provider_id,
            operation=operation,
            kind=ExternalCallFailureKind.CANCELLED,
            message=f"{provider_id} {operation} was cancelled before the call started",
            retryable=False,
        )
    return min(timeout, remaining)


def external_call_failure_details(exc: BaseException) -> dict[str, object]:
    """Return stable structured logging fields for one provider failure."""

    details: dict[str, object] = {
        "error_type": type(exc).__name__,
        "error": str(exc),
    }
    if isinstance(exc, ExternalCallError):
        details.update(
            {
                "external_provider": exc.provider_id,
                "failure_kind": exc.kind.value,
                "retryable": exc.retryable,
                "provider_operation": exc.operation,
            }
        )
        if exc.status_code is not None:
            details["http_status"] = exc.status_code
        if exc.failure_code is not None:
            details["failure_code"] = exc.failure_code.value
    return details
