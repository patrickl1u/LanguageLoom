"""Transport-neutral HTTP contracts for external providers."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import ContextManager, Protocol


@dataclass(frozen=True, slots=True)
class ExternalHttpRequest:
    """One typed HTTP request at an external provider boundary."""

    provider_id: str
    operation: str
    method: str
    url: str
    timeout_seconds: float
    accepted_statuses: frozenset[int]
    deadline_monotonic: float | None = None
    params: Mapping[str, object] | None = None
    json_body: object | None = None
    headers: Mapping[str, str] | None = None
    verify_ssl: bool = True

    def __post_init__(self) -> None:
        if not self.provider_id.strip() or not self.operation.strip():
            raise ValueError("provider_id and operation are required")
        if not self.method.strip() or not self.url.strip():
            raise ValueError("HTTP method and URL are required")
        if not self.accepted_statuses:
            raise ValueError("accepted_statuses must not be empty")
        if any(status < 100 or status > 599 for status in self.accepted_statuses):
            raise ValueError("accepted_statuses must contain valid HTTP status codes")


@dataclass(frozen=True, slots=True)
class ExternalHttpResponse:
    """Buffered response detached from a concrete HTTP transport."""

    status_code: int
    body: bytes
    encoding: str | None
    headers: tuple[tuple[str, str], ...]

    def header(self, name: str) -> str | None:
        """Return one response header using case-insensitive matching."""

        normalized_name = name.casefold()
        for header_name, value in self.headers:
            if header_name.casefold() == normalized_name:
                return value
        return None

    def decode_text(
        self,
        *,
        encoding: str | None = None,
        errors: str = "strict",
    ) -> str:
        """Decode the buffered body with an explicit or transport encoding."""

        return self.body.decode(encoding or self.encoding or "utf-8", errors=errors)

    def json(self) -> object:
        """Decode one JSON value without exposing a transport exception type."""

        try:
            payload: str | bytes = (
                self.body if self.encoding is None else self.decode_text()
            )
            return json.loads(payload)
        except (json.JSONDecodeError, LookupError, UnicodeError) as exc:
            raise ValueError("external HTTP response body is not valid JSON") from exc


class ExternalHttpByteStream(Protocol):
    """Transport-neutral byte stream owned by a client context manager."""

    @property
    def status_code(self) -> int:
        """Return the accepted HTTP response status."""
        ...

    def header(self, name: str) -> str | None:
        """Return one response header using case-insensitive matching."""
        ...

    def iter_bytes(self, *, chunk_size: int) -> Iterator[bytes]:
        """Yield response-body chunks or raise a typed external-call error."""
        ...


class ExternalHttpClient(Protocol):
    """Transport-neutral surface shared by external HTTP providers."""

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        """Execute one request or raise a typed external-call failure."""
        ...

    def open_stream(
        self,
        request: ExternalHttpRequest,
    ) -> ContextManager[ExternalHttpByteStream]:
        """Open one response stream owned by the returned context manager."""
        ...


def is_retryable_http_status(status_code: int) -> bool:
    """Return whether an HTTP rejection is normally safe to retry."""

    return status_code in {408, 409, 425, 429} or status_code >= 500
