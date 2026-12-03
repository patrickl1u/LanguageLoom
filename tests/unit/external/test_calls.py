"""Tests for shared external-call timeout and failure contracts."""

from __future__ import annotations

import unittest

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureCode,
    ExternalCallFailureKind,
    external_call_failure_details,
    resolve_external_call_timeout,
)


class ExternalCallTests(unittest.TestCase):
    def test_timeout_without_deadline_uses_configured_value(self) -> None:
        timeout = resolve_external_call_timeout(
            12.5,
            provider_id="provider",
            operation="lookup",
            monotonic=lambda: 50.0,
        )

        self.assertEqual(timeout, 12.5)

    def test_deadline_caps_configured_timeout(self) -> None:
        timeout = resolve_external_call_timeout(
            12.5,
            provider_id="provider",
            operation="lookup",
            deadline_monotonic=54.0,
            monotonic=lambda: 50.0,
        )

        self.assertEqual(timeout, 4.0)

    def test_expired_deadline_raises_typed_cancellation(self) -> None:
        with self.assertRaises(ExternalCallError) as raised:
            resolve_external_call_timeout(
                12.5,
                provider_id="provider",
                operation="lookup",
                deadline_monotonic=50.0,
                monotonic=lambda: 50.0,
            )

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.CANCELLED)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(raised.exception.provider_id, "provider")
        self.assertEqual(raised.exception.operation, "lookup")

    def test_timeout_and_deadline_must_be_positive_finite_values(self) -> None:
        for value in (0.0, -1.0, float("inf"), float("nan")):
            with self.subTest(timeout=value), self.assertRaises(ValueError):
                resolve_external_call_timeout(
                    value,
                    provider_id="provider",
                    operation="lookup",
                )
        with self.assertRaises(ValueError):
            resolve_external_call_timeout(
                1.0,
                provider_id="provider",
                operation="lookup",
                deadline_monotonic=float("inf"),
            )

    def test_timeout_requires_provider_and_operation_identity(self) -> None:
        for provider_id, operation in (("", "lookup"), ("provider", "")):
            with self.subTest(provider_id=provider_id, operation=operation), self.assertRaises(ValueError):
                resolve_external_call_timeout(
                    1.0,
                    provider_id=provider_id,
                    operation=operation,
                )

    def test_failure_details_include_typed_metadata(self) -> None:
        error = ExternalCallError(
            provider_id="provider",
            operation="lookup",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="unavailable",
            retryable=True,
        )

        self.assertEqual(
            external_call_failure_details(error),
            {
                "error_type": "ExternalCallError",
                "error": "unavailable",
                "external_provider": "provider",
                "failure_kind": "unavailable",
                "retryable": True,
                "provider_operation": "lookup",
            },
        )

    def test_failure_details_include_optional_transport_failure_code(self) -> None:
        error = ExternalCallError(
            provider_id="provider",
            operation="lookup",
            kind=ExternalCallFailureKind.TRANSPORT,
            failure_code=ExternalCallFailureCode.TLS_VERIFICATION_FAILED,
            message="TLS verification failed",
            retryable=False,
        )

        self.assertEqual(
            external_call_failure_details(error)["failure_code"],
            "tls_verification_failed",
        )

    def test_tls_failure_code_requires_fatal_transport_failure(self) -> None:
        for kind, retryable in (
            (ExternalCallFailureKind.UNAVAILABLE, False),
            (ExternalCallFailureKind.TRANSPORT, True),
        ):
            with self.subTest(kind=kind, retryable=retryable), self.assertRaises(
                ValueError
            ):
                ExternalCallError(
                    provider_id="provider",
                    operation="lookup",
                    kind=kind,
                    failure_code=ExternalCallFailureCode.TLS_VERIFICATION_FAILED,
                    message="incoherent TLS failure",
                    retryable=retryable,
                )


if __name__ == "__main__":
    unittest.main()
