"""Bounded, non-retrying Kubernetes transport with no credential disclosure."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.registration import cluster_http


class Response(BytesIO):
    def __init__(self, body: bytes, status: int = 200) -> None:
        super().__init__(body)
        self.status = status


class RegistrationClusterHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.token = Path(directory.name) / "token"
        self.token.write_text("synthetic-token", encoding="ascii")
        self.ca = Path(directory.name) / "ca.crt"
        self.response = Response(b'{"kind":"Pod"}')
        self.connection = Mock()
        self.connection.getresponse.side_effect = lambda: self.response
        self.factory = Mock(return_value=self.connection)
        self.addCleanup(patch.stopall)
        patch.object(cluster_http, "HTTPSConnection", self.factory).start()
        self.ssl = patch.object(cluster_http.ssl, "create_default_context").start()
        self.api = cluster_http.RegistrationClusterHttp(token_path=self.token, ca_path=self.ca)

    def test_fixed_peer_tls_ca_rotated_credentials_and_closed_response(self) -> None:
        path = "/api/v1/namespaces/onboarding/pods/desktop"
        self.assertEqual(self.api.request("GET", path), {"kind": "Pod"})
        self.ssl.assert_called_once_with(cafile=str(self.ca))
        self.assertEqual(self.factory.call_args.args, ("kubernetes.default.svc",))
        self.assertEqual(self.connection.request.call_args.kwargs["headers"]["Authorization"],
                         "Bearer synthetic-token")
        self.assertTrue(self.response.closed)
        self.connection.close.assert_called_once()
        self.token.write_text("rotated-token", encoding="ascii")
        self.response = Response(b'{"kind":"Status"}')
        self.api.request("DELETE", path, {"preconditions": {"uid": "old-uid"}})
        self.assertEqual(self.connection.request.call_args.kwargs["headers"]["Authorization"],
                         "Bearer rotated-token")
        self.assertIn('"uid": "old-uid"', self.connection.request.call_args.kwargs["body"])

    def test_errors_and_redirects_never_retry_or_expose_the_response_body(self) -> None:
        for status in (302, 401, 403, 409, 500):
            with self.subTest(status=status):
                self.connection.reset_mock()
                self.response = Response(b"private response content", status)
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status}") as raised:
                    self.api.request("DELETE", "/api/v1/namespaces/onboarding/pods/desktop")
                self.assertNotIn("private response content", str(raised.exception))
                self.assertNotIn("synthetic-token", str(raised.exception))
                self.connection.request.assert_called_once()
                self.connection.close.assert_called_once()
                self.assertTrue(self.response.closed)

    def test_absence_and_malformed_or_oversized_responses(self) -> None:
        self.response = Response(b"not returned", 404)
        self.assertIsNone(self.api.request("GET", "/api/v1/namespaces/onboarding/pods/desktop"))
        for body in (b"not json", b"[]", b"x" * (1024 * 1024 + 1)):
            with self.subTest(size=len(body)):
                self.response = Response(body)
                with self.assertRaises(ValueError):
                    self.api.request("GET", "/api/v1/namespaces/onboarding/pods/desktop")
                self.assertTrue(self.response.closed)

    def test_invalid_credentials_or_paths_do_not_connect(self) -> None:
        for credential in ("", "x" * 16385, "token" + " " * 16385, "token\nAuthorization: bad"):
            with self.subTest(length=len(credential)):
                self.token.write_text(credential, encoding="ascii")
                with self.assertRaises(ValueError):
                    self.api.request("GET", "/api/v1/namespaces/onboarding/pods/desktop")
        with self.assertRaises(ValueError):
            self.api.request("POST", "https://untrusted.invalid")
        self.factory.assert_not_called()

    def test_expired_request_stops_reading_and_closes_connection(self) -> None:
        with patch.object(cluster_http.time, "monotonic", side_effect=[0.0, 1.0, 11.0]):
            with self.assertRaises(TimeoutError):
                self.api.request("GET", "/api/v1/namespaces/onboarding/pods/desktop")
        self.assertTrue(self.response.closed)
        self.connection.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
