"""Tests for committed mutation and post-write synchronization outcomes."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    MutationRecoveryRequiredError,
    MutationWriteGuard,
    PostWriteSyncState,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
    armed_mutation,
    finish_post_write_sync,
    pending_mutation,
    preflight_mutation_sync,
)
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


class _Repository:
    def __init__(
        self,
        *,
        sync_after_write: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.sync_after_write = sync_after_write
        self.error = error
        self.sync_calls = 0

    def sync_full(self) -> None:
        self.sync_calls += 1
        if self.error is not None:
            raise self.error


class _TypedSyncError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = SimpleNamespace(value=code)
        self.retryable = retryable


class MutationResultTests(unittest.TestCase):
    def test_successful_preflight_returns_mutation_receipt(self) -> None:
        repository = _Repository()

        receipt = preflight_mutation_sync(repository)

        self.assertEqual(receipt.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertTrue(receipt.allows_mutation)
        self.assertEqual(repository.sync_calls, 1)

    def test_disabled_preflight_records_not_requested_without_syncing(self) -> None:
        repository = _Repository(sync_after_write=False)

        receipt = preflight_mutation_sync(repository)

        self.assertEqual(receipt.state, PreWriteSyncState.NOT_REQUESTED)
        self.assertTrue(receipt.allows_mutation)
        self.assertEqual(repository.sync_calls, 0)

    def test_full_sync_preflight_raises_safe_blocker_with_original_cause(self) -> None:
        original = _TypedSyncError("full_sync_required", retryable=False)
        repository = _Repository(error=original)

        with self.assertRaises(PreWriteSyncBlockedError) as raised:
            preflight_mutation_sync(repository)

        self.assertIn("Nothing was saved", str(raised.exception))
        self.assertIn("No full upload or replacement", str(raised.exception))
        self.assertIn("/setup", str(raised.exception))
        self.assertNotIn("full_sync_required", str(raised.exception))
        self.assertIs(raised.exception.__cause__, original)
        self.assertEqual(
            raised.exception.outcome.state,
            PreWriteSyncState.BLOCKED,
        )
        self.assertEqual(
            raised.exception.outcome.error_code,
            "full_sync_required",
        )

    def test_transport_preflight_raises_safe_retryable_failure(self) -> None:
        repository = _Repository(error=ConnectionResetError("secret detail"))

        with self.assertRaises(PreWriteSyncRetryableError) as raised:
            preflight_mutation_sync(repository)

        self.assertTrue(raised.exception.retryable)
        self.assertIn("please retry", str(raised.exception))
        self.assertNotIn("secret detail", str(raised.exception))
        self.assertEqual(
            raised.exception.outcome.state,
            PreWriteSyncState.RETRYABLE_FAILURE,
        )

    def test_successful_sync_is_separate_from_known_commit(self) -> None:
        repository = _Repository()
        result = finish_post_write_sync(
            repository,
            pending_mutation(
                MutationIdentity("mutation-1"),
                pre_sync=_ready_preflight(),
            ),
        )

        self.assertEqual(result.pre_sync.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(result.sync.state, PostWriteSyncState.SYNCHRONIZED)
        self.assertEqual(repository.sync_calls, 1)

    def test_disabled_sync_is_not_reported_as_synchronized(self) -> None:
        repository = _Repository(sync_after_write=False)
        result = finish_post_write_sync(
            repository,
            pending_mutation(
                MutationIdentity("mutation-2"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.NOT_REQUESTED),
            ),
        )

        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertEqual(repository.sync_calls, 0)

    def test_transport_failure_leaves_mutation_committed_and_pending(self) -> None:
        repository = _Repository(error=ConnectionResetError("lost response"))
        result = finish_post_write_sync(
            repository,
            pending_mutation(
                MutationIdentity("mutation-3"),
                pre_sync=_ready_preflight(),
            ),
        )

        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.error_type, "ConnectionResetError")

    def test_typed_full_sync_failure_blocks_without_message_matching(self) -> None:
        repository = _Repository(
            error=_TypedSyncError("full_sync_required", retryable=False)
        )
        result = finish_post_write_sync(
            repository,
            pending_mutation(
                MutationIdentity("mutation-4"),
                pre_sync=_ready_preflight(),
            ),
        )

        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.error_code, "full_sync_required")

    def test_pending_mutation_rejects_failed_preflight_receipt(self) -> None:
        with self.assertRaises(PreWriteSyncBlockedError):
            pending_mutation(
                MutationIdentity("mutation-rejected"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.BLOCKED),
            )

    def test_post_write_sync_rejects_an_unfinalized_armed_intent(self) -> None:
        repository = _Repository()

        with self.assertRaisesRegex(ValueError, "finalized through"):
            finish_post_write_sync(
                repository,
                armed_mutation(
                    MutationIdentity("unfinalized-intent"),
                    pre_sync=_ready_preflight(),
                ),
            )

        self.assertEqual(repository.sync_calls, 0)

    def test_write_guard_arms_before_call_and_blocks_without_syncing_on_failure(
        self,
    ) -> None:
        repository = _Repository()
        coordinator = ImmediateMutationSyncCoordinator()
        pre_sync = coordinator.preflight(repository)
        guard = MutationWriteGuard(
            coordinator,
            repository,
            armed_mutation(
                MutationIdentity("guarded-write"),
                pre_sync=pre_sync,
            ),
        )

        def fail_after_arm() -> None:
            self.assertEqual(coordinator.arm_calls, 1)
            raise ConnectionResetError("private write detail")

        with self.assertRaises(MutationRecoveryRequiredError) as raised:
            guard.run(fail_after_arm, may_write=True)

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )
        self.assertNotIn("private write detail", str(raised.exception))


def _ready_preflight() -> PreWriteSyncOutcome:
    return PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)


if __name__ == "__main__":
    unittest.main()
