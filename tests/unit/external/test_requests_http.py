"""Tests for the requests-backed external HTTP adapter."""

from __future__ import annotations

import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Barrier, Event, Thread, get_ident
from unittest.mock import Mock, patch

import requests

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureCode,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpRequest
from anki_builder_app.external.requests_http import RequestsHttpClient, WorkerRequestsHttpClient


class RequestsHttpClientTests(unittest.TestCase):
    def test_explicit_close_never_reuses_a_single_response_socket(self) -> None:
        class SingleResponseHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                super().setup()
                self.responded = False

            def do_POST(self) -> None:
                if self.responded:
                    # Model AnkiConnect closing a socket after its first response,
                    # with a second POST arriving before the close is observed.
                    self.close_connection = True
                    return
                self.responded = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                self.wfile.flush()
                # The pinned server ignores the request's close directive and
                # omits the close response header. Retain the socket until EOF
                # or another POST to make the reuse race deterministic.
                self.close_connection = False

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), SingleResponseHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        session = requests.Session()
        session.trust_env = False
        client = RequestsHttpClient(session)
        try:
            for headers in ({"Connection": "close"}, {"connection": "keep-alive, CLOSE"}):
                with self.subTest(headers=headers):
                    request = ExternalHttpRequest(
                        provider_id="single-response-server", operation="suspend",
                        method="POST", url=f"http://127.0.0.1:{server.server_port}",
                        timeout_seconds=2, accepted_statuses=frozenset({200}),
                        headers=headers,
                    )
                    self.assertEqual(client.execute(request).json(), {})
                    self.assertEqual(client.execute(request).json(), {})
        finally:
            session.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

    def test_buffered_request_returns_neutral_response_and_closes_adapter_response(
        self,
    ) -> None:
        response = _response(
            body=b'{"enabled":true}',
            headers={"Content-Type": "application/json", "X-Trace": "one"},
        )
        session = Mock()
        session.request.return_value = response
        client = RequestsHttpClient(session)

        result = client.execute(
            ExternalHttpRequest(
                provider_id="provider",
                operation="lookup",
                method="post",
                url="https://example.invalid/data",
                timeout_seconds=12.0,
                accepted_statuses=frozenset({200}),
                params={"q": "term"},
                json_body={"enabled": True},
                headers={"User-Agent": "tests"},
                verify_ssl=False,
            )
        )

        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.header("content-type"), "application/json")
        self.assertEqual(result.decode_text(), '{"enabled":true}')
        self.assertEqual(result.json(), {"enabled": True})
        response.close.assert_called_once_with()
        session.close.assert_not_called()
        session.request.assert_called_once_with(
            "POST",
            "https://example.invalid/data",
            timeout=12.0,
            stream=False,
            verify=False,
            params={"q": "term"},
            json={"enabled": True},
            headers={"User-Agent": "tests"},
        )

    def test_deadline_caps_timeout_and_expired_deadline_skips_io(self) -> None:
        session = Mock()
        session.request.return_value = _response()
        client = RequestsHttpClient(session)
        request = _request(deadline_monotonic=time.monotonic() + 2, timeout_seconds=30)

        client.execute(request)

        timeout = session.request.call_args.kwargs["timeout"]
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 2)

        session.reset_mock()
        with self.assertRaises(ExternalCallError) as raised:
            client.execute(_request(deadline_monotonic=time.monotonic() - 1))
        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.CANCELLED)
        session.request.assert_not_called()

    def test_late_buffered_response_is_closed_before_cancellation(self) -> None:
        response = _response()
        session = Mock()
        session.request.return_value = response
        cancellation = ExternalCallError(
            provider_id="provider",
            operation="lookup",
            kind=ExternalCallFailureKind.CANCELLED,
            message="caller deadline expired",
            retryable=False,
        )
        with (
            patch(
                "anki_builder_app.external.requests_http.resolve_external_call_timeout",
                side_effect=(1.0, cancellation),
            ),
            self.assertRaises(ExternalCallError) as raised,
        ):
            RequestsHttpClient(session).execute(_request(deadline_monotonic=1.0))

        self.assertIs(raised.exception, cancellation)
        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.CANCELLED)
        response.close.assert_called_once_with()

    def test_buffered_rejection_is_typed_and_closes_response(self) -> None:
        for status_code, retryable in ((400, False), (429, True), (503, True)):
            with self.subTest(status_code=status_code):
                response = _response(status_code=status_code)
                session = Mock()
                session.request.return_value = response

                with self.assertRaises(ExternalCallError) as raised:
                    RequestsHttpClient(session).execute(_request())

                self.assertEqual(raised.exception.kind, ExternalCallFailureKind.REJECTED)
                self.assertEqual(raised.exception.status_code, status_code)
                self.assertEqual(raised.exception.retryable, retryable)
                response.close.assert_called_once_with()

    def test_requests_failures_are_classified(self) -> None:
        cases = (
            (
                requests.exceptions.Timeout("slow"),
                ExternalCallFailureKind.TIMEOUT,
                True,
                None,
            ),
            (
                requests.exceptions.SSLError("cert"),
                ExternalCallFailureKind.TRANSPORT,
                False,
                ExternalCallFailureCode.TLS_VERIFICATION_FAILED,
            ),
            (
                requests.exceptions.ConnectionError("down"),
                ExternalCallFailureKind.UNAVAILABLE,
                True,
                None,
            ),
            (
                requests.exceptions.RequestException("broken"),
                ExternalCallFailureKind.TRANSPORT,
                True,
                None,
            ),
        )
        for source_error, kind, retryable, failure_code in cases:
            with self.subTest(kind=kind, retryable=retryable):
                session = Mock()
                session.request.side_effect = source_error
                with self.assertRaises(ExternalCallError) as raised:
                    RequestsHttpClient(session).execute(_request())
                self.assertEqual(raised.exception.kind, kind)
                self.assertEqual(raised.exception.retryable, retryable)
                self.assertEqual(raised.exception.failure_code, failure_code)

    def test_deadline_limited_timeout_is_cancellation(self) -> None:
        session = Mock()
        session.request.side_effect = requests.exceptions.Timeout("slow")
        with self.assertRaises(ExternalCallError) as raised:
            RequestsHttpClient(session).execute(
                _request(timeout_seconds=30, deadline_monotonic=time.monotonic() + 2)
            )

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.CANCELLED)
        self.assertFalse(raised.exception.retryable)

    def test_mid_stream_failure_is_classified_and_response_is_closed(self) -> None:
        response = _response()

        def chunks(*, chunk_size: int):
            self.assertEqual(chunk_size, 64)
            yield b"partial"
            raise requests.exceptions.Timeout("slow")

        response.iter_content.side_effect = chunks
        session = Mock()
        session.request.return_value = response

        with self.assertRaises(ExternalCallError) as raised:
            with RequestsHttpClient(session).open_stream(_request()) as stream:
                list(stream.iter_bytes(chunk_size=64))

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.TIMEOUT)
        self.assertTrue(raised.exception.retryable)
        response.close.assert_called_once_with()

    def test_early_stream_exit_closes_response(self) -> None:
        response = _response()
        response.iter_content.return_value = iter((b"first", b"second"))
        session = Mock()
        session.request.return_value = response

        with RequestsHttpClient(session).open_stream(_request()) as stream:
            self.assertEqual(next(stream.iter_bytes(chunk_size=32)), b"first")

        response.close.assert_called_once_with()
        self.assertTrue(session.request.call_args.kwargs["stream"])

    def test_explicit_close_preserves_stream_until_context_exit(self) -> None:
        response = _response()
        response.iter_content.return_value = iter((b"first", b"second"))
        session = Mock(spec=requests.Session)
        session.request.return_value = response

        with RequestsHttpClient(session).open_stream(
            _request(headers={"Connection": "close"}),
        ) as stream:
            self.assertEqual(list(stream.iter_bytes(chunk_size=32)), [b"first", b"second"])
            session.close.assert_not_called()

        response.close.assert_called_once_with()
        session.close.assert_called_once_with()


class WorkerRequestsHttpClientTests(unittest.TestCase):
    def test_workers_reuse_only_their_own_session_and_close_all_owned_sessions(self) -> None:
        sessions = []
        ready = Barrier(2)

        def factory():
            owner = get_ident()
            session = Mock(spec=requests.Session)

            def request(*args, **kwargs):
                self.assertEqual(get_ident(), owner)
                return _response()

            session.request.side_effect = request
            sessions.append(session)
            return session

        client = WorkerRequestsHttpClient(factory)

        def worker():
            client.execute(_request())
            ready.wait(timeout=5)
            client.execute(_request())

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [pool.submit(worker) for _ in range(2)]
                for job in jobs:
                    job.result(timeout=5)
        finally:
            client.close()
        client.close()
        self.assertEqual(len(sessions), 2)
        for session in sessions:
            self.assertEqual(session.request.call_count, 2)
            session.close.assert_called_once_with()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            client.execute(_request())

    def test_shutdown_does_not_close_a_session_while_stream_is_owned(self) -> None:
        entered, release, closing = Event(), Event(), Event()
        response = _response()
        session = Mock(spec=requests.Session)
        session.request.return_value = response
        client = WorkerRequestsHttpClient(lambda: session)

        def stream():
            with client.open_stream(_request()):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release stream")
                session.close.assert_not_called()

        def close():
            closing.set()
            client.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            reader = pool.submit(stream)
            try:
                self.assertTrue(entered.wait(5))
                closer = pool.submit(close)
                self.assertTrue(closing.wait(5))
                session.close.assert_not_called()
            finally:
                release.set()
            reader.result(timeout=5)
            closer.result(timeout=5)
        response.close.assert_called_once_with()
        session.close.assert_called_once_with()


def _request(
    *,
    timeout_seconds: float = 1.0,
    deadline_monotonic: float | None = None,
    headers: dict[str, str] | None = None,
) -> ExternalHttpRequest:
    return ExternalHttpRequest(
        provider_id="provider",
        operation="lookup",
        method="GET",
        url="https://example.invalid",
        timeout_seconds=timeout_seconds,
        deadline_monotonic=deadline_monotonic,
        accepted_statuses=frozenset({200}),
        headers=headers,
    )


def _response(
    *,
    status_code: int = 200,
    body: bytes = b"{}",
    encoding: str | None = "utf-8",
    headers: dict[str, str] | None = None,
) -> Mock:
    response = Mock(spec=requests.Response)
    response.status_code = status_code
    response.content = body
    response.encoding = encoding
    response.headers = headers or {}
    return response


if __name__ == "__main__":
    unittest.main()
