"""Requests-backed adapter for the neutral external HTTP boundary."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, ContextManager
from threading import Condition, local

import requests

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureCode,
    ExternalCallFailureKind,
    resolve_external_call_timeout,
)
from anki_builder_app.external.http import (
    ExternalHttpByteStream,
    ExternalHttpRequest,
    ExternalHttpResponse,
    is_retryable_http_status,
)


@dataclass(slots=True)
class _RequestsHttpByteStream:
    response: requests.Response
    provider_id: str
    operation: str
    timeout_seconds: float
    deadline_limited: bool

    @property
    def status_code(self) -> int:
        return self.response.status_code

    def header(self, name: str) -> str | None:
        value = self.response.headers.get(name)
        return None if value is None else str(value)

    def iter_bytes(self, *, chunk_size: int) -> Iterator[bytes]:
        try:
            for chunk in self.response.iter_content(chunk_size=chunk_size):
                yield bytes(chunk)
        except requests.exceptions.RequestException as exc:
            raise _classify_requests_exception(
                exc,
                provider_id=self.provider_id,
                operation=self.operation,
                timeout_seconds=self.timeout_seconds,
                deadline_limited=self.deadline_limited,
            ) from exc


class RequestsHttpClient:
    """Requests adapter with common timeout, status, and failure policy."""

    def __init__(self, session: requests.Session) -> None:
        self._session = session

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        """Execute and detach one buffered response from requests."""

        response, timeout, deadline_limited = self._send_request(
            request,
            stream=False,
        )
        try:
            try:
                return ExternalHttpResponse(
                    status_code=response.status_code,
                    body=bytes(response.content),
                    encoding=response.encoding,
                    headers=tuple(
                        (str(name), str(value))
                        for name, value in response.headers.items()
                    ),
                )
            except requests.exceptions.RequestException as exc:
                raise _classify_requests_exception(
                    exc,
                    provider_id=request.provider_id,
                    operation=request.operation,
                    timeout_seconds=timeout,
                    deadline_limited=deadline_limited,
                ) from exc
        finally:
            self._release_response(response, request)

    def open_stream(
        self,
        request: ExternalHttpRequest,
    ) -> ContextManager[ExternalHttpByteStream]:
        """Open a typed byte stream and close requests state on context exit."""

        return self._open_stream(request)

    @contextmanager
    def _open_stream(
        self,
        request: ExternalHttpRequest,
    ) -> Iterator[ExternalHttpByteStream]:
        response, timeout, deadline_limited = self._send_request(
            request,
            stream=True,
        )
        try:
            yield _RequestsHttpByteStream(
                response=response,
                provider_id=request.provider_id,
                operation=request.operation,
                timeout_seconds=timeout,
                deadline_limited=deadline_limited,
            )
        finally:
            self._release_response(response, request)

    def _release_response(
        self, response: requests.Response, request: ExternalHttpRequest,
    ) -> None:
        try:
            response.close()
        finally:
            self._close_requested_pool(request)

    def _close_requested_pool(self, request: ExternalHttpRequest) -> None:
        if any(
            name.lower() == "connection"
            and "close" in {token.strip().lower() for token in value.split(",")}
            for name, value in (request.headers or {}).items()
        ):
            # A server can close without advertising it in its response. The
            # request directive must still prevent reuse; never replay a write.
            self._session.close()

    def _send_request(
        self,
        request: ExternalHttpRequest,
        *,
        stream: bool,
    ) -> tuple[requests.Response, float, bool]:
        timeout = resolve_external_call_timeout(
            request.timeout_seconds,
            provider_id=request.provider_id,
            operation=request.operation,
            deadline_monotonic=request.deadline_monotonic,
        )
        deadline_limited = (
            request.deadline_monotonic is not None
            and timeout < request.timeout_seconds
        )
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "stream": stream,
            "verify": request.verify_ssl,
        }
        if request.params is not None:
            kwargs["params"] = request.params
        if request.json_body is not None:
            kwargs["json"] = request.json_body
        if request.headers is not None:
            kwargs["headers"] = request.headers

        try:
            response = self._session.request(
                request.method.upper(),
                request.url,
                **kwargs,
            )
        except requests.exceptions.RequestException as exc:
            self._close_requested_pool(request)
            raise _classify_requests_exception(
                exc,
                provider_id=request.provider_id,
                operation=request.operation,
                timeout_seconds=timeout,
                deadline_limited=deadline_limited,
            ) from exc

        try:
            resolve_external_call_timeout(
                request.timeout_seconds,
                provider_id=request.provider_id,
                operation=request.operation,
                deadline_monotonic=request.deadline_monotonic,
            )
            if response.status_code not in request.accepted_statuses:
                raise ExternalCallError(
                    provider_id=request.provider_id,
                    operation=request.operation,
                    kind=ExternalCallFailureKind.REJECTED,
                    message=(
                        f"{request.provider_id} {request.operation} returned "
                        f"HTTP {response.status_code}"
                    ),
                    retryable=is_retryable_http_status(response.status_code),
                    status_code=response.status_code,
                )
        except BaseException:
            self._release_response(response, request)
            raise
        return response, timeout, deadline_limited


class WorkerRequestsHttpClient:
    """Own a separate requests session per worker, draining before closure.

    Requests sessions contain mutable cookies and configuration. A session is
    reused only by its creating thread, including while consuming a stream.
    """

    def __init__(self, session_factory: Callable[[], requests.Session]) -> None:
        self._session_factory = session_factory
        self._worker = local()
        self._sessions: list[requests.Session] = []
        self._condition = Condition()
        self._active = 0
        self._closed = False

    @contextmanager
    def _lease(self) -> Iterator[RequestsHttpClient]:
        with self._condition:
            if self._closed:
                raise RuntimeError("External HTTP client is closed")
            client = getattr(self._worker, "client", None)
            if client is None:
                session = self._session_factory()
                client = RequestsHttpClient(session)
                self._sessions.append(session)
                self._worker.client = client
            self._active += 1
        try:
            yield client
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        with self._lease() as client:
            return client.execute(request)

    @contextmanager
    def open_stream(self, request: ExternalHttpRequest) -> Iterator[ExternalHttpByteStream]:
        with self._lease() as client, client.open_stream(request) as stream:
            yield stream

    def close(self) -> None:
        """Reject new work, wait for owned responses, and close each session."""
        with self._condition:
            self._closed = True
            self._condition.wait_for(lambda: self._active == 0)
            sessions, self._sessions = self._sessions, []
        for session in sessions:
            session.close()


def _classify_requests_exception(
    exc: requests.exceptions.RequestException,
    *,
    provider_id: str,
    operation: str,
    timeout_seconds: float,
    deadline_limited: bool,
) -> ExternalCallError:
    """Map one requests failure to the shared external-call contract."""

    if isinstance(exc, requests.exceptions.Timeout):
        return ExternalCallError(
            provider_id=provider_id,
            operation=operation,
            kind=(
                ExternalCallFailureKind.CANCELLED
                if deadline_limited
                else ExternalCallFailureKind.TIMEOUT
            ),
            message=(
                f"{provider_id} {operation} exceeded the caller deadline"
                if deadline_limited
                else f"{provider_id} {operation} timed out after {timeout_seconds:g} seconds"
            ),
            retryable=not deadline_limited,
        )
    if isinstance(exc, requests.exceptions.SSLError):
        return ExternalCallError(
            provider_id=provider_id,
            operation=operation,
            kind=ExternalCallFailureKind.TRANSPORT,
            message=f"{provider_id} {operation} failed TLS verification",
            retryable=False,
            failure_code=ExternalCallFailureCode.TLS_VERIFICATION_FAILED,
        )
    if isinstance(exc, requests.exceptions.ConnectionError):
        return ExternalCallError(
            provider_id=provider_id,
            operation=operation,
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message=f"{provider_id} {operation} could not reach the configured server",
            retryable=True,
        )
    return ExternalCallError(
        provider_id=provider_id,
        operation=operation,
        kind=ExternalCallFailureKind.TRANSPORT,
        message=f"{provider_id} {operation} transport failed",
        retryable=True,
    )
