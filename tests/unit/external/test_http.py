"""Tests for dependency-neutral external HTTP values and policy."""

from __future__ import annotations

import unittest

from anki_builder_app.external.http import (
    ExternalHttpRequest,
    ExternalHttpResponse,
    is_retryable_http_status,
)


class ExternalHttpValueTests(unittest.TestCase):
    def test_request_requires_identity_target_and_accepted_statuses(self) -> None:
        valid = dict(
            provider_id="provider",
            operation="lookup",
            method="GET",
            url="https://example.invalid",
            timeout_seconds=1.0,
            accepted_statuses=frozenset({200}),
        )
        for changes in (
            {"provider_id": ""},
            {"operation": ""},
            {"method": ""},
            {"url": ""},
            {"accepted_statuses": frozenset()},
            {"accepted_statuses": frozenset({99})},
            {"accepted_statuses": frozenset({600})},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                ExternalHttpRequest(**(valid | changes))

    def test_response_exposes_headers_text_and_json_without_adapter_types(self) -> None:
        response = ExternalHttpResponse(
            status_code=200,
            body='{"message":"caf\u00e9"}'.encode(),
            encoding="utf-8",
            headers=(("Content-Type", "application/json"), ("X-Trace", "one")),
        )

        self.assertEqual(response.header("content-type"), "application/json")
        self.assertEqual(response.header("X-TRACE"), "one")
        self.assertIsNone(response.header("missing"))
        self.assertEqual(response.decode_text(), '{"message":"caf\u00e9"}')
        self.assertEqual(response.json(), {"message": "caf\u00e9"})

    def test_explicit_text_encoding_and_error_policy_are_honored(self) -> None:
        response = ExternalHttpResponse(
            status_code=200,
            body=b"caf\xe9\xff",
            encoding=None,
            headers=(),
        )

        self.assertEqual(
            response.decode_text(encoding="latin-1"),
            "caf\u00e9\u00ff",
        )
        self.assertEqual(
            response.decode_text(encoding="utf-8", errors="replace"),
            "caf\ufffd\ufffd",
        )

    def test_retryable_status_policy_is_transport_independent(self) -> None:
        self.assertFalse(is_retryable_http_status(404))
        for status_code in (408, 409, 425, 429, 500, 503):
            with self.subTest(status_code=status_code):
                self.assertTrue(is_retryable_http_status(status_code))


if __name__ == "__main__":
    unittest.main()
