"""Tests for progress synchronization before practice reads."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.infrastructure.anki.sync_policy import (
    PracticeProgressSyncPolicy,
    PracticeSyncRequiredError,
)


class PracticeProgressSyncPolicyTests(unittest.TestCase):
    def test_disabled_preflight_does_not_sync_client(self) -> None:
        client = FakeClient()

        PracticeProgressSyncPolicy(
            client,
            sync_fence=FakeFence(),
            sync_before_progress=False,
        ).ensure_fresh_progress()

        self.assertEqual(client.sync_calls, 0)

    def test_successful_preflight_runs_full_sync(self) -> None:
        client = FakeClient()
        fence = FakeFence()
        policy = PracticeProgressSyncPolicy(client, sync_fence=fence)

        policy.ensure_fresh_progress()

        self.assertEqual(fence.calls, 1)
        self.assertEqual(client.sync_calls, 1)

    def test_sync_failure_is_wrapped_when_stale_progress_is_forbidden(self) -> None:
        policy = PracticeProgressSyncPolicy(
            FakeClient(error=RuntimeError("offline")),
            sync_fence=FakeFence(),
        )

        with self.assertRaises(PracticeSyncRequiredError) as raised:
            policy.ensure_fresh_progress()

        self.assertIsInstance(raised.exception.__cause__, RuntimeError)

    def test_sync_failure_is_tolerated_when_stale_progress_is_allowed(self) -> None:
        policy = PracticeProgressSyncPolicy(
            FakeClient(error=RuntimeError("offline")),
            sync_fence=FakeFence(),
            allow_stale_progress=True,
        )

        policy.ensure_fresh_progress()

    def test_stale_progress_setting_does_not_bypass_canonical_fence(self) -> None:
        client = FakeClient()
        policy = PracticeProgressSyncPolicy(
            client,
            sync_fence=FakeFence(error=PracticeSyncRequiredError("recovery pending")),
            allow_stale_progress=True,
        )

        with self.assertRaisesRegex(PracticeSyncRequiredError, "recovery pending"):
            policy.ensure_fresh_progress()

        self.assertEqual(client.sync_calls, 0)


class FakeFence:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    def ensure_sync_safe(self) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error


class FakeClient:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.sync_calls = 0

    def sync_full(self) -> None:
        self.sync_calls += 1
        if self.error is not None:
            raise self.error


if __name__ == "__main__":
    unittest.main()
