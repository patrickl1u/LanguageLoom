"""Tests for durable post-write synchronization coordination."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.helpers.canonical_users import CanonicalDatabaseTemplate

from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.models import (
    AnkiSyncErrorCode,
    AnkiSyncMode,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationIdentity,
    MutationRecoveryRequiredError,
    MutationResult,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
    RemoteMutationStateConflictError,
    armed_mutation,
    no_change_mutation,
    pending_mutation,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition,
    parse_mutation_postcondition,
)
from anki_builder_app.user_sync.mutation_outcome_repository import (
    SqliteCommittedMutationOutcomeStore,
)
from anki_builder_app.user_sync.post_write import DurableMutationSyncCoordinator
from anki_builder_app.user_sync.models import (
    AnkiUserSyncFailure,
    AnkiUserSyncQueueJob,
    AnkiUserSyncWorkKind,
)
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.models import StudyTarget

from tests.helpers.post_write_sync import (
    _Repository,
    _account,
    _coordinator,
    _operation,
)


class DurableMutationSyncCoordinatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.database_template = CanonicalDatabaseTemplate(cls)

    def test_foreground_media_is_durably_claimed_and_completed_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            user = users.identities.create_user("Foreground media")
            users.accounts.upsert_account(_account(user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            def during_media():
                job = queue.list_jobs()[0]
                self.assertEqual(job.status, "running")
                self.assertTrue(job.lease_token)
                self.assertIsNone(queue.claim_next())
                self.assertIsNone(queue.claim_foreground_media(job.id, app_user_id=user.id))
                self.assertIsNone(queue.claim_foreground_media(job.id, app_user_id=user.id + 1))
            repository = _Repository(app_user_id=user.id, media_pending=False, on_media=during_media)
            coordinator = _coordinator(users, user.id)
            intent = armed_mutation(MutationIdentity("immediate-media"), pre_sync=coordinator.preflight(repository))
            coordinator.arm(repository, intent)
            result = coordinator.complete(repository, intent)
            self.assertIs(coordinator.complete(repository, intent), result)
            self.assertEqual(result.sync.state, PostWriteSyncState.SYNCHRONIZED)
            self.assertEqual(repository.sync_calls, 2)
            self.assertEqual(repository.media_calls, [10])
            self.assertEqual(queue.list_jobs()[0].status, "succeeded")
            # A new persistence instance sees completion after restart.
            saved = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id("immediate-media")
            self.assertEqual(saved.sync_state, "synchronized")

    def test_foreground_media_error_retains_committed_card_and_bounded_retry(self) -> None:
        for retryable in (True, False):
            with self.subTest(retryable=retryable), tempfile.TemporaryDirectory() as temp_dir:
                users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
                user = users.identities.create_user("Media error")
                users.accounts.upsert_account(_account(user.id))
                repository = _Repository(app_user_id=user.id, media_error=AnkiSyncError(
                    job_id="upload", mode=AnkiSyncMode.MEDIA, code=AnkiSyncErrorCode.MEDIA_SYNC_FAILED,
                    message="upload rejected", retryable=retryable,
                ))
                coordinator = _coordinator(users, user.id)
                intent = armed_mutation(MutationIdentity("media-error"), pre_sync=coordinator.preflight(repository))
                coordinator.arm(repository, intent)
                result = coordinator.complete(repository, intent)
                self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
                job = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()[0]
                self.assertEqual(job.status, "pending" if retryable else "failed")
                self.assertEqual(job.attempts, 1)
                self.assertEqual(job.lease_token, "")
                saved = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id("media-error")
                self.assertEqual(saved.sync_state, "media_pending" if retryable else "media_failed")

    def test_account_switch_during_preflight_does_not_publish_old_sync_as_new_success(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            user = users.identities.create_user("Switch during sync")
            original = users.accounts.upsert_account(_account(user.id))

            class SwitchingRepository(_Repository):
                def sync_full(self):
                    users.accounts.upsert_account(replace(
                        original, anki_profile_name="ReplacementProfile",
                        registration_status="syncing", sync_status="pending",
                    ))

            with self.assertRaises(PreWriteSyncRetryableError):
                _coordinator(users, user.id).preflight(SwitchingRepository(app_user_id=user.id))
            replacement = users.accounts.account_for_user(user.id)
            self.assertEqual(replacement.sync_status, "pending")
            self.assertEqual(replacement.last_successful_sync_at, "")
            self.assertEqual(replacement.last_sync_error, "")

    def test_unready_or_replaced_account_is_rejected_before_sync_without_projection(self):
        for change in ({"registration_status": "syncing"},
                       {"anki_profile_name": "ReplacementProfile"},
                       {"registration_payload_json": '{"syncKey":"new-account"}'}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temp_dir:
                users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
                user = users.identities.create_user("Stale request")
                account = users.accounts.upsert_account(replace(_account(user.id), **change))
                repository = _Repository(app_user_id=user.id)
                with self.assertRaises(PreWriteSyncBlockedError) as raised:
                    _coordinator(users, user.id).preflight(repository)
                self.assertEqual(raised.exception.outcome.error_code, "account_binding_changed")
                self.assertEqual(repository.sync_calls, 0)
                self.assertEqual(users.accounts.account_for_user(user.id), account)

    def test_preflight_rejects_repository_for_another_user_before_sync(self) -> None:
        coordinator = DurableMutationSyncCoordinator(
            unit_of_work=_FailingUnitOfWorkFactory(),
            app_user_id=7,
            operation_name="test_mutation",
        )
        repository = _Repository(app_user_id=8)

        with self.assertRaisesRegex(ValueError, "operation envelope"):
            coordinator.preflight(repository)

        self.assertEqual(repository.sync_calls, 0)

    def test_profile_owner_binds_to_external_actor_not_canonical_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Distinct Identity User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            profile = replace(_profile(app_user.id), owner_user_id=120000000000000006)
            operation = replace(
                _operation(app_user.id),
                actor_user_id=120000000000000006,
                profile_id=profile.profile_id,
            )
            repository = _Repository(operation=operation, profile=profile)
            coordinator = _coordinator(users, app_user.id)

            outcome = coordinator.preflight(repository)

        self.assertEqual(outcome.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(repository.sync_calls, 1)

    def test_armed_intent_rejects_repository_rebound_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Rebound Repository User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository(app_user_id=app_user.id)
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            repository.operation_context = replace(
                repository.operation_context,
                operation_id="different-operation",
            )
            repository.operation_id = "different-operation"

            with self.assertRaisesRegex(RuntimeError, "another envelope"):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("rebound-operation"),
                        pre_sync=pre_sync,
                    ),
                )

        self.assertEqual(repository.sync_calls, 1)

    def test_preflight_is_idempotent_for_one_operation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Idempotent User")
            users.accounts.upsert_account(_account(app_user.id))
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()

            first = coordinator.preflight(repository)
            second = coordinator.preflight(repository)

        self.assertIs(first, second)
        self.assertEqual(first.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(repository.sync_calls, 1)

    def test_disabled_preflight_is_cached_without_syncing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Disabled User")
            users.accounts.upsert_account(_account(app_user.id))
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()
            repository.sync_after_write = False

            receipt = coordinator.preflight(repository)
            cached = coordinator.preflight(repository)

        self.assertIs(receipt, cached)
        self.assertEqual(receipt.state, PreWriteSyncState.NOT_REQUESTED)
        self.assertEqual(repository.sync_calls, 0)

    def test_successful_preflight_clears_stale_blocked_account_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Recovered Preflight User")
            users.accounts.upsert_account(
                replace(
                    _account(app_user.id),
                    sync_status="blocked",
                    last_sync_error="full_sync_required",
                )
            )
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()

            receipt = coordinator.preflight(repository)
            result = coordinator.complete(
                repository,
                no_change_mutation(
                    MutationIdentity("no-change-after-recovery"),
                    pre_sync=receipt,
                ),
            )
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.commit_state, MutationCommitState.NO_CHANGES)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "succeeded")
        self.assertEqual(account.last_sync_error, "")

    def test_preflight_blocks_write_when_success_projection_cannot_persist(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Projection Failure User")
            users.accounts.upsert_account(_account(app_user.id))
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=2,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository()

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.preflight(repository)

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(unit_of_work.calls, 3)
        self.assertEqual(
            raised.exception.outcome.state,
            PreWriteSyncState.RETRYABLE_FAILURE,
        )
        self.assertEqual(
            raised.exception.outcome.error_code,
            "sync_tracking_unavailable",
        )

    def test_preflight_blocks_before_sync_when_outcome_fence_cannot_be_read(
        self,
    ) -> None:
        coordinator = DurableMutationSyncCoordinator(
            unit_of_work=_FailingUnitOfWorkFactory(),
            app_user_id=7,
            operation_name="test_mutation",
        )
        repository = _Repository(app_user_id=7)

        with self.assertRaises(PreWriteSyncRetryableError) as raised:
            coordinator.preflight(repository)

        self.assertEqual(repository.sync_calls, 0)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "sync_tracking_unavailable",
        )

    def test_full_sync_preflight_blocks_and_updates_account_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Preflight Blocked User")
            users.accounts.upsert_account(_account(app_user.id))
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(
                sync_error=_sync_error(AnkiSyncErrorCode.FULL_SYNC_REQUIRED)
            )

            with self.assertRaises(PreWriteSyncBlockedError) as first:
                coordinator.preflight(repository)
            with self.assertRaises(PreWriteSyncBlockedError) as cached:
                coordinator.preflight(repository)
            account = users.accounts.account_for_user(app_user.id)

        self.assertIs(first.exception, cached.exception)
        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, "full_sync_required")

    def test_retryable_preflight_fails_safe_and_updates_account_projection(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Preflight Retry User")
            users.accounts.upsert_account(_account(app_user.id))
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(
                sync_error=_sync_error(AnkiSyncErrorCode.DEADLINE_EXCEEDED)
            )

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.preflight(repository)
            account = users.accounts.account_for_user(app_user.id)

        self.assertTrue(raised.exception.retryable)
        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")
        self.assertEqual(account.last_sync_error, "deadline_exceeded")

    def test_complete_rejects_failed_preflight_receipt(self) -> None:
        coordinator = DurableMutationSyncCoordinator(
            unit_of_work=_FailingUnitOfWorkFactory(),
            app_user_id=7,
            operation_name="test_mutation",
        )
        mutation = MutationResult(
            identity=MutationIdentity("failed-preflight-receipt"),
            commit_state=MutationCommitState.COMMITTED,
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.BLOCKED),
            sync=PostWriteSyncOutcome(PostWriteSyncState.PENDING),
        )

        with self.assertRaises(PreWriteSyncBlockedError):
            coordinator.complete(_Repository(app_user_id=7), mutation)

    def test_complete_rejects_ready_receipt_without_issuing_preflight(self) -> None:
        coordinator = DurableMutationSyncCoordinator(
            unit_of_work=_FailingUnitOfWorkFactory(),
            app_user_id=7,
            operation_name="test_mutation",
        )
        repository = _Repository(app_user_id=7)

        with self.assertRaisesRegex(RuntimeError, "coordinator-issued preflight"):
            coordinator.complete(
                repository,
                armed_mutation(
                    MutationIdentity("unissued-preflight-receipt"),
                    pre_sync=_ready_preflight(),
                ),
            )

        self.assertEqual(repository.sync_calls, 0)

    def test_no_change_is_recorded_without_post_sync_or_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("No Change User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)

            result = coordinator.complete(
                repository,
                no_change_mutation(
                    MutationIdentity("mutation-no-change"),
                    pre_sync=pre_sync,
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-no-change"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "no_changes")
        self.assertEqual(jobs, [])

    def test_arm_persists_global_fence_before_the_first_write(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Armed Intent User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = armed_mutation(
                MutationIdentity("mutation-armed-before-write"),
                pre_sync=pre_sync,
            )

            armed = coordinator.arm(repository, intent)
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-armed-before-write"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertIs(armed, intent)
        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "armed")
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, "")
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(
            account.last_sync_error,
            "an interrupted Anki mutation must be inspected before synchronization",
        )

    def test_unresolved_armed_intent_blocks_later_preflight_before_sync(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Interrupted Intent User")
            users.accounts.upsert_account(_account(app_user.id))
            first_repository = _Repository()
            first = _coordinator(users, app_user.id)
            pre_sync = first.preflight(first_repository)
            first.arm(
                first_repository,
                armed_mutation(
                    MutationIdentity("mutation-interrupted-after-arm"),
                    pre_sync=pre_sync,
                ),
            )

            later_repository = _Repository()
            later = _coordinator(users, app_user.id)
            with self.assertRaises(PreWriteSyncBlockedError) as raised:
                later.preflight(later_repository)
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(first_repository.sync_calls, 1)
        self.assertEqual(later_repository.sync_calls, 0)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "mutation_recovery_required",
        )
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(
            account.last_sync_error,
            "an interrupted Anki mutation must be inspected before synchronization",
        )

    def test_arm_rechecks_global_fence_after_stale_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Stale Preflight User")
            users.accounts.upsert_account(_account(app_user.id))
            first_repository = _Repository()
            second_repository = _Repository()
            first = _coordinator(users, app_user.id)
            second = _coordinator(users, app_user.id)
            first_pre_sync = first.preflight(first_repository)
            second_pre_sync = second.preflight(second_repository)
            first_intent = first.arm(
                first_repository,
                armed_mutation(
                    MutationIdentity("mutation-wins-arm-race"),
                    pre_sync=first_pre_sync,
                ),
            )
            first_result = first.block(
                first_repository,
                first_intent,
                error_text="first mutation may have committed",
            )

            with self.assertRaises(PreWriteSyncBlockedError) as raised:
                second.arm(
                    second_repository,
                    armed_mutation(
                        MutationIdentity("mutation-loses-arm-race"),
                        pre_sync=second_pre_sync,
                    ),
                )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            first_outcome = store.outcome_by_id("mutation-wins-arm-race")
            second_outcome = store.outcome_by_id("mutation-loses-arm-race")
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(first_repository.sync_calls, 1)
        self.assertEqual(second_repository.sync_calls, 1)
        self.assertEqual(first_result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(first_result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(
            raised.exception.outcome.state,
            PreWriteSyncState.BLOCKED,
        )
        self.assertEqual(
            raised.exception.outcome.error_code,
            "mutation_recovery_required",
        )
        self.assertEqual(
            raised.exception.outcome.error_type,
            "UnresolvedMutationFenceError",
        )
        self.assertIsNotNone(first_outcome)
        self.assertEqual(first_outcome.commit_state, "committed")
        self.assertEqual(first_outcome.sync_state, "blocked")
        self.assertEqual(first_outcome.error_text, "first mutation may have committed")
        self.assertIsNone(second_outcome)
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(
            account.last_sync_error,
            "first mutation may have committed",
        )

    def test_arm_rechecks_active_worker_after_stale_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Stale Worker Preflight User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository(app_user_id=app_user.id)
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id)
            running = queue.claim_next()
            assert running is not None

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-loses-to-worker-claim"),
                        pre_sync=pre_sync,
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-loses-to-worker-claim"
            )
            jobs = {job.id: job for job in queue.list_jobs()}

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(
            raised.exception.outcome.state,
            PreWriteSyncState.RETRYABLE_FAILURE,
        )
        self.assertEqual(
            raised.exception.outcome.error_code,
            "sync_worker_active",
        )
        self.assertEqual(
            raised.exception.outcome.error_type,
            "AnkiUserSyncBusy",
        )
        self.assertEqual(
            raised.exception.outcome.error_text,
            "another Anki synchronization is active; nothing was saved",
        )
        self.assertIsNone(outcome)
        self.assertEqual(jobs[running.id].status, "running")
        self.assertEqual(jobs[running.id].lease_token, running.lease_token)

    def test_arm_ignores_another_users_active_worker_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Foreground Mutation User")
            worker_user = users.identities.create_user("Unrelated Worker User")
            users.accounts.upsert_account(_account(app_user.id))
            users.accounts.upsert_account(_account(worker_user.id))
            repository = _Repository(app_user_id=app_user.id)
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=worker_user.id)
            running = queue.claim_next()
            assert running is not None

            intent = armed_mutation(
                MutationIdentity("mutation-ignores-other-worker"),
                pre_sync=pre_sync,
            )
            armed = coordinator.arm(repository, intent)
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-ignores-other-worker"
            )
            jobs = {job.id: job for job in queue.list_jobs()}

        self.assertIs(armed, intent)
        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "armed")
        self.assertEqual(jobs[running.id].app_user_id, worker_user.id)
        self.assertEqual(jobs[running.id].status, "running")
        self.assertEqual(jobs[running.id].lease_token, running.lease_token)

    def test_arm_rechecks_conditioned_recovery_after_stale_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Stale Conditioned User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            profile = _profile(app_user.id)
            operation = replace(
                _operation(app_user.id),
                profile_id=profile.profile_id,
            )
            first_repository = _Repository(
                operation=operation,
                profile=profile,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            second_repository = _Repository(
                operation=operation,
                profile=profile,
            )
            first = _coordinator(users, app_user.id)
            second = _coordinator(users, app_user.id)
            first_pre_sync = first.preflight(first_repository)
            second_pre_sync = second.preflight(second_repository)
            first_intent = first.arm(
                first_repository,
                armed_mutation(
                    MutationIdentity("mutation-first-conditioned"),
                    pre_sync=first_pre_sync,
                ),
            )
            first_result = first.complete(
                first_repository,
                first_intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                second.arm(
                    second_repository,
                    armed_mutation(
                        MutationIdentity("mutation-second-conditioned"),
                        pre_sync=second_pre_sync,
                    ),
                )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            first_outcome = store.outcome_by_id("mutation-first-conditioned")
            second_outcome = store.outcome_by_id("mutation-second-conditioned")
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertEqual(first_result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(first_repository.sync_calls, 2)
        self.assertEqual(second_repository.sync_calls, 1)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "mutation_postcondition_pending",
        )
        self.assertEqual(
            raised.exception.outcome.error_type,
            "PendingMutationPostconditionError",
        )
        self.assertIsNotNone(first_outcome)
        self.assertEqual(first_outcome.sync_state, "pending")
        self.assertIsNone(second_outcome)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].status, "pending")
        self.assertEqual(
            jobs[0].work_kind,
            AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )

    def test_arm_preserves_legacy_empty_recovery_after_stale_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Legacy Pending User")
            users.accounts.upsert_account(_account(app_user.id))
            first_repository = _Repository(
                post_sync_error=_sync_error(AnkiSyncErrorCode.DEADLINE_EXCEEDED)
            )
            second_repository = _Repository()
            first = _coordinator(users, app_user.id)
            second = _coordinator(users, app_user.id)
            first_pre_sync = first.preflight(first_repository)
            second_pre_sync = second.preflight(second_repository)
            first_intent = first.arm(
                first_repository,
                armed_mutation(
                    MutationIdentity("legacy-pending-first"),
                    pre_sync=first_pre_sync,
                ),
            )
            first_result = first.complete(first_repository, first_intent)

            second_intent = second.arm(
                second_repository,
                armed_mutation(
                    MutationIdentity("legacy-pending-second"),
                    pre_sync=second_pre_sync,
                ),
            )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            first_outcome = store.outcome_by_id("legacy-pending-first")
            second_outcome = store.outcome_by_id("legacy-pending-second")

        self.assertEqual(first_result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(second_intent.commit_state, MutationCommitState.ARMED)
        self.assertIsNotNone(first_outcome)
        self.assertEqual(first_outcome.postcondition_json, "")
        self.assertIsNotNone(second_outcome)
        self.assertEqual(second_outcome.commit_state, "armed")

    def test_arm_rejects_stale_preflight_after_recovery_enters_maintenance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Maintenance Race User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)

            with SqliteCanonicalUnitOfWorkFactory(users.database).open() as work:
                account = work.accounts.account_for_user(app_user.id)
                assert account is not None
                work.accounts.upsert_account(
                    replace(
                        account,
                        registration_status="maintenance",
                        sync_status="maintenance",
                    )
                )

            with self.assertRaises(PreWriteSyncBlockedError) as raised:
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-loses-to-maintenance"),
                        pre_sync=pre_sync,
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-loses-to-maintenance"
            )
            persisted_account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "mutation_recovery_required",
        )
        self.assertIsNone(outcome)
        self.assertIsNotNone(persisted_account)
        self.assertEqual(persisted_account.registration_status, "maintenance")

    def test_arm_rejects_stale_preflight_after_user_is_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Deleted Race User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)

            with SqliteCanonicalUnitOfWorkFactory(users.database).open() as work:
                work.identities.delete_user(app_user.id)

            with self.assertRaises(PreWriteSyncBlockedError):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-loses-to-deletion"),
                        pre_sync=pre_sync,
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-loses-to-deletion"
            )

        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNone(outcome)

    def test_no_change_after_arm_clears_fence_with_compare_and_swap(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Armed No Change User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            identity = MutationIdentity("mutation-armed-no-change")
            pre_sync = coordinator.preflight(repository)
            coordinator.arm(
                repository,
                armed_mutation(identity, pre_sync=pre_sync),
            )

            result = coordinator.complete(
                repository,
                no_change_mutation(identity, pre_sync=pre_sync),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                identity.operation_id
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)
            later_repository = _Repository()
            later_receipt = _coordinator(users, app_user.id).preflight(later_repository)

        self.assertEqual(result.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "no_changes")
        self.assertEqual(outcome.sync_state, "not_requested")
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "succeeded")
        self.assertEqual(account.last_sync_error, "")
        self.assertEqual(later_receipt.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(later_repository.sync_calls, 1)

    def test_armed_no_change_finalization_failure_retains_durable_fence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("No Change Fence Failure User")
            users.accounts.upsert_account(_account(app_user.id))
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=4,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository()
            identity = MutationIdentity("mutation-no-change-fence-failure")
            pre_sync = coordinator.preflight(repository)
            coordinator.arm(
                repository,
                armed_mutation(identity, pre_sync=pre_sync),
            )

            with self.assertRaises(MutationRecoveryRequiredError) as raised:
                coordinator.complete(
                    repository,
                    no_change_mutation(identity, pre_sync=pre_sync),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                identity.operation_id
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        result = raised.exception.mutation
        self.assertEqual(unit_of_work.calls, 4)
        self.assertEqual(repository.sync_calls, 1)
        self.assertFalse(raised.exception.retryable)
        self.assertIn("Do not retry", str(raised.exception))
        self.assertIsNotNone(result)
        self.assertEqual(result.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.error_code, "sync_tracking_unavailable")
        self.assertEqual(result.sync.error_type, "OSError")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "armed")
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, "")
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(
            account.last_sync_error,
            "an interrupted Anki mutation must be inspected before synchronization",
        )

    def test_block_records_committed_blocker_without_synchronizing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Partial Write User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-partial-write"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.block(
                repository,
                intent,
                error_text="primary note changed before audio failed",
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-partial-write"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.error_code, "mutation_recovery_required")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "committed")
        self.assertEqual(outcome.sync_state, "blocked")
        self.assertEqual(outcome.error_text, "primary note changed before audio failed")
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(
            account.last_sync_error,
            "primary note changed before audio failed",
        )

    def test_disabled_post_write_sync_is_recorded_without_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Manual Sync User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            repository.sync_after_write = False
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-manual-sync"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-manual-sync"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertEqual(repository.sync_calls, 0)
        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "not_requested")
        self.assertEqual(jobs, [])

    def test_no_change_tracking_failure_after_preflight_is_best_effort(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Untracked No Change User")
            users.accounts.upsert_account(_account(app_user.id))
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=2,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository()
            repository.sync_after_write = False
            pre_sync = coordinator.preflight(repository)

            result = coordinator.complete(
                repository,
                no_change_mutation(
                    MutationIdentity("untracked-no-change"),
                    pre_sync=pre_sync,
                ),
            )

        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertEqual(unit_of_work.calls, 2)

    def test_mutation_outcome_rejects_blank_or_reowned_operation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            first_user = users.identities.create_user("First Owner")
            second_user = users.identities.create_user("Second Owner")
            store = SqliteCommittedMutationOutcomeStore(users.database)
            mutation = pending_mutation(
                MutationIdentity("owned-mutation"),
                pre_sync=_ready_preflight(),
            )

            with self.assertRaisesRegex(ValueError, "operation name is required"):
                store.record(
                    mutation,
                    app_user_id=first_user.id,
                    operation_name=" ",
                )
            store.record(
                mutation,
                app_user_id=first_user.id,
                operation_name="add_card",
            )
            with self.assertRaisesRegex(PermissionError, "already owned"):
                store.record(
                    mutation,
                    app_user_id=second_user.id,
                    operation_name="edit_card",
                )
            self.assertIsNone(store.outcome_by_id("missing-mutation"))

    def test_server_recovery_discards_blocked_and_armed_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            recovered_user = users.identities.create_user("Recovered User")
            armed_user = users.identities.create_user("Armed Recovery User")
            other_user = users.identities.create_user("Other User")
            store = SqliteCommittedMutationOutcomeStore(users.database)
            blocked = replace(
                pending_mutation(
                    MutationIdentity("discard-me"),
                    pre_sync=_ready_preflight(),
                ),
                sync=PostWriteSyncOutcome(
                    PostWriteSyncState.BLOCKED,
                    error_code="full_sync_required",
                    error_type="AnkiSyncError",
                    error_text="full sync required",
                    sync_job_id="recovery-job",
                ),
            )
            pending = pending_mutation(
                MutationIdentity("keep-pending"),
                pre_sync=_ready_preflight(),
            )
            other_blocked = replace(
                blocked,
                identity=MutationIdentity("other-user-blocked"),
            )
            armed = armed_mutation(
                MutationIdentity("discard-armed"),
                pre_sync=_ready_preflight(),
            )
            store.record(
                blocked,
                app_user_id=recovered_user.id,
                operation_name="add_card",
                sync_job_id="recovery-job",
            )
            store.record(
                pending,
                app_user_id=recovered_user.id,
                operation_name="edit_card",
            )
            store.record(
                other_blocked,
                app_user_id=other_user.id,
                operation_name="add_card",
                sync_job_id="other-recovery-job",
            )
            store.arm(
                armed,
                app_user_id=armed_user.id,
                operation_name="rebuild_cards",
            )

            discarded_blocked = store.discard_blocked_for_user(recovered_user.id)
            discarded_armed = store.discard_blocked_for_user(armed_user.id)
            repeated_blocked = store.discard_blocked_for_user(recovered_user.id)
            repeated_armed = store.discard_blocked_for_user(armed_user.id)
            kept_pending = store.outcome_by_id("keep-pending")
            kept_other = store.outcome_by_id("other-user-blocked")

        self.assertEqual(len(discarded_blocked), 1)
        self.assertEqual(len(discarded_armed), 1)
        blocked_outcome = discarded_blocked[0]
        armed_outcome = discarded_armed[0]
        self.assertEqual(blocked_outcome.commit_state, "committed")
        self.assertEqual(
            blocked_outcome.sync_state,
            "discarded_by_server_recovery",
        )
        self.assertEqual(blocked_outcome.sync_job_id, "recovery-job")
        self.assertEqual(blocked_outcome.error_code, "full_sync_required")
        self.assertEqual(blocked_outcome.error_type, "AnkiSyncError")
        self.assertEqual(blocked_outcome.error_text, "full sync required")
        self.assertEqual(armed_outcome.commit_state, "armed")
        self.assertEqual(
            armed_outcome.sync_state,
            "discarded_by_server_recovery",
        )
        self.assertEqual(repeated_blocked, ())
        self.assertEqual(repeated_armed, ())
        self.assertEqual(kept_pending.sync_state, "pending")
        self.assertEqual(kept_other.sync_state, "blocked")

    def test_server_recovery_terminalizes_every_replaced_local_write_state(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            recovered_user = users.identities.create_user("Recovered User")
            other_user = users.identities.create_user("Other User")
            store = SqliteCommittedMutationOutcomeStore(users.database)
            ready = _ready_preflight()
            replaced_states = (
                PostWriteSyncState.NOT_REQUESTED,
                PostWriteSyncState.PENDING,
                PostWriteSyncState.MEDIA_PENDING,
                PostWriteSyncState.BLOCKED,
                PostWriteSyncState.REMOTE_STATE_CONFLICT,
            )
            for state in replaced_states:
                mutation_id = f"replaced-{state.value}"
                store.record(
                    replace(
                        pending_mutation(
                            MutationIdentity(mutation_id),
                            pre_sync=ready,
                        ),
                        sync=PostWriteSyncOutcome(state),
                    ),
                    app_user_id=recovered_user.id,
                    operation_name="add_card",
                )
            store.record(
                replace(
                    pending_mutation(
                        MutationIdentity("keep-synchronized"),
                        pre_sync=ready,
                    ),
                    sync=PostWriteSyncOutcome(PostWriteSyncState.SYNCHRONIZED),
                ),
                app_user_id=recovered_user.id,
                operation_name="add_card",
            )
            store.record(
                pending_mutation(
                    MutationIdentity("other-user-pending"),
                    pre_sync=ready,
                ),
                app_user_id=other_user.id,
                operation_name="add_card",
            )

            discarded = store.discard_for_server_recovery(
                recovered_user.id,
                ("exact-superseded-job",),
            )

            self.assertEqual(
                {outcome.mutation_id for outcome in discarded},
                {f"replaced-{state.value}" for state in replaced_states},
            )
            for state in replaced_states:
                outcome = store.outcome_by_id(f"replaced-{state.value}")
                assert outcome is not None
                self.assertEqual(
                    outcome.sync_state,
                    PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                )
            synchronized = store.outcome_by_id("keep-synchronized")
            other_pending = store.outcome_by_id("other-user-pending")
            assert synchronized is not None
            assert other_pending is not None
            self.assertEqual(
                synchronized.sync_state,
                PostWriteSyncState.SYNCHRONIZED.value,
            )
            self.assertEqual(
                other_pending.sync_state,
                PostWriteSyncState.PENDING.value,
            )

    def test_records_recovery_before_sync_and_schedules_media_after_success(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Mutation User")
            users.accounts.upsert_account(_account(app_user.id))
            store = SqliteCommittedMutationOutcomeStore(users.database)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            observed_before_sync: list[tuple[str, str, str]] = []

            def inspect_recovery() -> None:
                outcome = store.outcome_by_id("mutation-1")
                jobs = queue.list_jobs()
                self.assertIsNotNone(outcome)
                self.assertEqual(len(jobs), 1)
                account = users.accounts.account_for_user(app_user.id)
                assert account is not None
                observed_before_sync.append(
                    (outcome.sync_state, jobs[0].status, account.sync_status)
                )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(on_sync=inspect_recovery)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-1"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = store.outcome_by_id("mutation-1")
            job = queue.list_jobs()[0]
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(
            observed_before_sync,
            [("pending", "pending", "pending")],
        )
        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.pre_sync.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(result.sync.state, PostWriteSyncState.MEDIA_PENDING)
        self.assertEqual(result.sync.sync_job_id, job.id)
        self.assertEqual(result.sync.error_code, "")
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertTrue(job.not_before_at)
        self.assertEqual(job.error_text, "")
        self.assertEqual(outcome.commit_state, "committed")
        self.assertEqual(outcome.sync_state, "media_pending")
        self.assertEqual(outcome.sync_job_id, job.id)
        self.assertEqual(outcome.error_code, "")
        self.assertEqual(outcome.error_text, "")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "media_pending")
        self.assertEqual(account.last_sync_error, "")

    def test_condition_is_persisted_before_sync_and_proven_before_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Mutation Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            operation = replace(
                _operation(app_user.id),
                profile_id=profile.profile_id,
            )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            observed_json: list[str] = []

            def inspect_recovery() -> None:
                outcome = store.outcome_by_id("mutation-proof")
                assert outcome is not None
                observed_json.append(outcome.postcondition_json)

            repository = _Repository(
                operation=operation,
                profile=profile,
                on_sync=inspect_recovery,
                note_rows=[_postcondition_note_row()],
                card_rows=[{"cardId": 70, "deckName": "Deck"}],
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-proof"),
                    pre_sync=pre_sync,
                ),
            )
            condition = build_note_cards_postcondition(
                profile,
                note_key_field="NoteKey",
                targets=((7, "note-key", True, {"Definition": "definition"}),),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=condition,
            )
            outcome = store.outcome_by_id("mutation-proof")

        self.assertEqual(result.sync.state, PostWriteSyncState.MEDIA_PENDING)
        self.assertEqual(len(observed_json), 1)
        self.assertEqual(parse_mutation_postcondition(observed_json[0]), condition)
        self.assertEqual(
            parse_mutation_postcondition(outcome.postcondition_json), condition
        )
        self.assertEqual(repository.note_info_calls, [[7]])
        self.assertEqual(repository.card_info_calls, [[70]])

    def test_foreground_postcondition_conflict_is_terminal_and_unfenced(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Missing Mutation User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                note_rows=[],
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-missing"),
                    pre_sync=pre_sync,
                ),
            )
            condition = build_note_cards_postcondition(
                profile,
                note_key_field="NoteKey",
                targets=((7, "note-key", True, {"Definition": "definition"}),),
            )

            with self.assertRaises(RemoteMutationStateConflictError) as raised:
                coordinator.complete(
                    repository,
                    intent,
                    postcondition=condition,
                )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            outcome = store.outcome_by_id("mutation-missing")
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            unresolved = store.has_unresolved_for_user(app_user.id)
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.REMOTE_STATE_CONFLICT,
        )
        self.assertEqual(outcome.sync_state, "remote_state_conflict")
        self.assertFalse(unresolved)
        self.assertEqual(jobs[0].status, "failed")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")
        self.assertIn("did not match", account.last_sync_error)

    def test_foreground_conflict_preserves_terminal_state_when_recovery_won_race(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Terminal Proof Race User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            profile = _profile(app_user.id)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            succeeded_job_ids: list[str] = []

            def complete_recovery_job() -> None:
                recovery = next(
                    job
                    for job in queue.list_jobs()
                    if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                )
                queue.schedule_pending(
                    recovery,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                running = queue.claim_next()
                assert running is not None
                succeeded_job_ids.append(running.id)
                queue.complete_success(
                    running,
                    registration_payload_json='{"syncKey":"worker-proof"}',
                )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=complete_recovery_job,
                note_rows=[],
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("conditioned-terminal-race"),
                    pre_sync=pre_sync,
                ),
            )

            with self.assertRaises(RemoteMutationStateConflictError):
                coordinator.complete(
                    repository,
                    intent,
                    postcondition=build_note_cards_postcondition(
                        profile,
                        note_key_field="NoteKey",
                        targets=((7, "note-key", True, {"Definition": "definition"}),),
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "conditioned-terminal-race"
            )
            jobs = {job.id: job for job in queue.list_jobs()}
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(jobs[succeeded_job_ids[0]].status, "succeeded")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "remote_state_conflict")
        self.assertEqual(outcome.sync_job_id, succeeded_job_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")

    def test_foreground_conflict_stays_terminal_when_recovery_job_is_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Missing Proof Race User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            profile = _profile(app_user.id)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=lambda: queue.delete_for_user(app_user.id),
                note_rows=[],
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("conditioned-missing-race"),
                    pre_sync=pre_sync,
                ),
            )

            with self.assertRaises(RemoteMutationStateConflictError):
                coordinator.complete(
                    repository,
                    intent,
                    postcondition=build_note_cards_postcondition(
                        profile,
                        note_key_field="NoteKey",
                        targets=((7, "note-key", True, {"Definition": "definition"}),),
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "conditioned-missing-race"
            )
            unverified = SqliteCommittedMutationOutcomeStore(
                users.database
            ).has_unverified_postcondition_for_user(app_user.id)
            jobs = queue.list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(jobs, [])
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "remote_state_conflict")
        self.assertFalse(unverified)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")

    def test_foreground_conflict_remains_pending_for_active_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Active Proof Race User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            profile = _profile(app_user.id)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            running_job_ids: list[str] = []

            def claim_recovery_job() -> None:
                recovery = next(
                    job
                    for job in queue.list_jobs()
                    if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                )
                queue.schedule_pending(
                    recovery,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                running = queue.claim_next()
                assert running is not None
                running_job_ids.append(running.id)

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=claim_recovery_job,
                note_rows=[],
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("conditioned-active-race"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "conditioned-active-race"
            )
            jobs = {job.id: job for job in queue.list_jobs()}

        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.sync_job_id, running_job_ids[0])
        self.assertEqual(jobs[running_job_ids[0]].status, "running")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, running_job_ids[0])

    def test_transient_foreground_postcondition_read_uses_durable_recovery(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Deferred Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-proof-retry"),
                    pre_sync=pre_sync,
                ),
            )
            condition = build_note_cards_postcondition(
                profile,
                note_key_field="NoteKey",
                targets=((7, "note-key", True, {"Definition": "definition"}),),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=condition,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-proof-retry"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.error_code, "postcondition_verification_pending")
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(result.sync.sync_job_id, job.id)
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, job.id)
        self.assertEqual(
            parse_mutation_postcondition(outcome.postcondition_json),
            condition,
        )
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_transient_verification_uses_exact_running_worker_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Running Proof Receipt User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            running_job_ids: list[str] = []

            def claim_worker_recovery() -> None:
                running_job_ids.append(_claim_recovery_now(queue).id)

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=claim_worker_recovery,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-running-proof-receipt"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-running-proof-receipt"
            )

        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.sync_job_id, running_job_ids[0])
        self.assertEqual(result.sync.error_code, "")
        self.assertEqual(result.sync.error_type, "")
        self.assertEqual(result.sync.error_text, "")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.error_code, "")
        self.assertEqual(outcome.error_type, "")
        self.assertEqual(outcome.error_text, "")

    def test_transient_verification_preserves_worker_success_race(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Worker Proof Success User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            worker_job_ids: list[str] = []

            def complete_worker_recovery() -> None:
                running = _claim_recovery_now(queue)
                worker_job_ids.append(running.id)
                queue.complete_success(
                    running,
                    registration_payload_json='{"syncKey":"worker-proof"}',
                )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=complete_worker_recovery,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-worker-proof-success"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-worker-proof-success"
            )
            jobs = queue.list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.sync.state, PostWriteSyncState.SYNCHRONIZED)
        self.assertEqual(result.sync.sync_job_id, worker_job_ids[0])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, worker_job_ids[0])
        self.assertEqual(jobs[0].status, "succeeded")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "synchronized")
        self.assertEqual(outcome.sync_job_id, worker_job_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "succeeded")
        self.assertEqual(
            account.registration_payload_json,
            '{"syncKey":"worker-proof"}',
        )

    def test_transient_verification_preserves_worker_media_transition(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Worker Media Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            worker_job_ids: list[str] = []

            def transition_worker_to_media() -> None:
                running = _claim_recovery_now(queue)
                worker_job_ids.append(running.id)
                queue.defer(
                    running,
                    delay_seconds=15,
                    registration_payload_json='{"syncKey":"worker-media"}',
                    work_kind=AnkiUserSyncWorkKind.MEDIA,
                )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=transition_worker_to_media,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-worker-media-proof"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-worker-media-proof"
            )
            jobs = queue.list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.sync.state, PostWriteSyncState.MEDIA_PENDING)
        self.assertEqual(result.sync.sync_job_id, worker_job_ids[0])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, worker_job_ids[0])
        self.assertEqual(jobs[0].status, "pending")
        self.assertEqual(jobs[0].work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "media_pending")
        self.assertEqual(outcome.sync_job_id, worker_job_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "media_pending")
        self.assertEqual(
            account.registration_payload_json,
            '{"syncKey":"worker-media"}',
        )

    def test_transient_verification_preserves_worker_terminal_block(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Worker Blocked Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            worker_job_ids: list[str] = []

            def block_worker_recovery() -> None:
                running = _claim_recovery_now(queue)
                worker_job_ids.append(running.id)
                queue.complete_failure(
                    running,
                    AnkiUserSyncFailure(
                        message="worker found an unrecoverable sync failure",
                        error_code="worker_sync_blocked",
                        error_type="WorkerSyncBlockedError",
                        retryable=False,
                    ),
                )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=block_worker_recovery,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-worker-proof-blocked"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-worker-proof-blocked"
            )
            jobs = queue.list_jobs()

        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.sync_job_id, worker_job_ids[0])
        self.assertEqual(result.sync.error_code, "worker_sync_blocked")
        self.assertEqual(result.sync.error_type, "WorkerSyncBlockedError")
        self.assertEqual(
            result.sync.error_text,
            "worker found an unrecoverable sync failure",
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].status, "failed")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "blocked")
        self.assertEqual(outcome.sync_job_id, worker_job_ids[0])

    def test_transient_verification_preserves_server_discard_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Server Discard Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))

            def publish_server_discard() -> None:
                with users.database.connect() as connection:
                    connection.execute(
                        """
                        UPDATE anki_mutation_outcomes
                        SET sync_state = 'discarded_by_server_recovery',
                            error_code = '',
                            error_type = '',
                            error_text = '',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE mutation_id = 'mutation-server-discard-proof'
                          AND app_user_id = ?
                          AND operation_name = 'test_mutation'
                          AND sync_state = 'pending'
                        """,
                        (app_user.id,),
                    )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=publish_server_discard,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-server-discard-proof"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
                postcondition=build_note_cards_postcondition(
                    profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-server-discard-proof"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertEqual(
            result.sync.state,
            PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY,
        )
        self.assertEqual(result.sync.sync_job_id, jobs[0].id)
        self.assertEqual(result.sync.error_code, "")
        self.assertEqual(result.sync.error_type, "")
        self.assertEqual(result.sync.error_text, "")
        self.assertEqual(len(jobs), 1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "discarded_by_server_recovery")

    def test_transient_verification_preserves_worker_terminal_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Worker Conflict Proof User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            worker_job_ids: list[str] = []

            def fail_worker_recovery() -> None:
                running = _claim_recovery_now(queue)
                worker_job_ids.append(running.id)
                queue.complete_failure(
                    running,
                    AnkiUserSyncFailure(
                        message="worker found changed managed content",
                        error_code="remote_state_conflict",
                        error_type="MutationPostconditionMismatchError",
                        retryable=False,
                    ),
                )

            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
                on_sync=fail_worker_recovery,
                postcondition_read_error=TimeoutError("reader unavailable"),
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-worker-proof-conflict"),
                    pre_sync=pre_sync,
                ),
            )

            with self.assertRaises(RemoteMutationStateConflictError) as raised:
                coordinator.complete(
                    repository,
                    intent,
                    postcondition=build_note_cards_postcondition(
                        profile,
                        note_key_field="NoteKey",
                        targets=((7, "note-key", True, {"Definition": "definition"}),),
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-worker-proof-conflict"
            )
            jobs = queue.list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.REMOTE_STATE_CONFLICT,
        )
        self.assertEqual(
            raised.exception.mutation.sync.error_text,
            "worker found changed managed content",
        )
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, worker_job_ids[0])
        self.assertEqual(jobs[0].status, "failed")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "remote_state_conflict")
        self.assertEqual(outcome.error_code, "remote_state_conflict")
        self.assertEqual(outcome.sync_job_id, worker_job_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")
        self.assertEqual(
            account.last_sync_error,
            "worker found changed managed content",
        )

    def test_retryable_sync_failure_returns_commit_and_releases_recovery_job(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Retry User")
            users.accounts.upsert_account(_account(app_user.id))
            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(
                post_sync_error=_sync_error(AnkiSyncErrorCode.DEADLINE_EXCEEDED)
            )
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-retry"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-retry"
            )
            job = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()[0]
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.sync_job_id, job.id)
        self.assertEqual(result.sync.error_code, "deadline_exceeded")
        self.assertEqual(result.sync.error_type, "AnkiSyncError")
        self.assertEqual(result.sync.error_text, "deadline_exceeded")
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertEqual(job.not_before_at, "")
        self.assertEqual(job.error_text, "deadline_exceeded")
        self.assertEqual(outcome.commit_state, "committed")
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, job.id)
        self.assertEqual(outcome.error_code, "deadline_exceeded")
        self.assertEqual(outcome.error_type, "AnkiSyncError")
        self.assertEqual(outcome.error_text, "deadline_exceeded")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")
        self.assertEqual(account.last_sync_error, "deadline_exceeded")

    def test_full_sync_rejection_blocks_recovery_without_replaying_mutation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Blocked User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository(
                post_sync_error=_sync_error(AnkiSyncErrorCode.FULL_SYNC_REQUIRED)
            )
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-blocked"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-blocked"
            )
            job = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()[0]
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.error_code, "full_sync_required")
        self.assertEqual(result.sync.error_type, "AnkiSyncError")
        self.assertEqual(result.sync.error_text, "full_sync_required")
        self.assertEqual(job.status, "failed")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertEqual(job.not_before_at, "")
        self.assertEqual(job.error_text, "full_sync_required")
        self.assertEqual(outcome.commit_state, "committed")
        self.assertEqual(outcome.sync_state, "blocked")
        self.assertEqual(outcome.sync_job_id, job.id)
        self.assertEqual(outcome.error_code, "full_sync_required")
        self.assertEqual(outcome.error_type, "AnkiSyncError")
        self.assertEqual(outcome.error_text, "full_sync_required")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, "full_sync_required")

    def test_active_worker_lease_blocks_foreground_preflight_before_sync(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Interleaved Mutation User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id)
            running = queue.claim_next()
            assert running is not None

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()
            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.preflight(repository)
            jobs = {job.id: job for job in queue.list_jobs()}
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-interleaved"
            )
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 0)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "sync_worker_active",
        )
        self.assertEqual(raised.exception.outcome.error_type, "AnkiUserSyncBusy")
        self.assertEqual(
            raised.exception.outcome.error_text,
            "another Anki synchronization is active; nothing was saved",
        )
        self.assertEqual(jobs[running.id].status, "running")
        self.assertEqual(jobs[running.id].lease_token, running.lease_token)
        self.assertIsNone(outcome)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")
        self.assertEqual(
            account.last_sync_error,
            "another Anki synchronization is active; nothing was saved",
        )

    def test_successful_preflight_resolves_pending_recovery_for_no_change(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Recovered No Change User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            store = SqliteCommittedMutationOutcomeStore(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            prior = pending_mutation(
                MutationIdentity("mutation-awaiting-recovery"),
                pre_sync=_ready_preflight(),
            )
            store.record(
                prior,
                app_user_id=app_user.id,
                operation_name="add_card",
                sync_job_id=recovery.id,
            )
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)

            pre_sync = coordinator.preflight(repository)
            result = coordinator.complete(
                repository,
                no_change_mutation(
                    MutationIdentity("mutation-no-change-after-recovery"),
                    pre_sync=pre_sync,
                ),
            )
            job = {job.id: job for job in queue.list_jobs()}[recovery.id]
            recovered_outcome = store.outcome_by_id("mutation-awaiting-recovery")
            no_change_outcome = store.outcome_by_id("mutation-no-change-after-recovery")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(result.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(result.sync.state, PostWriteSyncState.NOT_REQUESTED)
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertTrue(job.not_before_at)
        self.assertEqual(job.error_text, "")
        self.assertIsNotNone(recovered_outcome)
        self.assertEqual(recovered_outcome.commit_state, "committed")
        self.assertEqual(recovered_outcome.sync_state, "media_pending")
        self.assertEqual(recovered_outcome.sync_job_id, recovery.id)
        self.assertEqual(recovered_outcome.error_code, "")
        self.assertEqual(recovered_outcome.error_text, "")
        self.assertIsNotNone(no_change_outcome)
        self.assertEqual(no_change_outcome.commit_state, "no_changes")
        self.assertEqual(no_change_outcome.sync_state, "not_requested")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "media_pending")
        self.assertEqual(account.last_sync_error, "")

    def test_conditioned_pending_recovery_blocks_later_preflight_before_sync(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Conditioned Pending User")
            users.accounts.upsert_account(_account(app_user.id))
            users.targets.upsert_target(_target(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            store = SqliteCommittedMutationOutcomeStore(users.database)
            profile = _profile(app_user.id)
            condition = build_note_cards_postcondition(
                profile,
                note_key_field="NoteKey",
                targets=((7, "note-key", True, {"Definition": "definition"}),),
            )
            store.record(
                pending_mutation(
                    MutationIdentity("conditioned-awaiting-worker"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="recreate_card",
                sync_job_id=recovery.id,
                postcondition=condition,
            )
            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
            )
            coordinator = _coordinator(users, app_user.id)

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.preflight(repository)

            job = {item.id: item for item in queue.list_jobs()}[recovery.id]
            outcome = store.outcome_by_id("conditioned-awaiting-worker")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(repository.sync_calls, 0)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "mutation_postcondition_pending",
        )
        self.assertEqual(
            raised.exception.outcome.error_type,
            "MutationPostconditionPending",
        )
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(
            parse_mutation_postcondition(outcome.postcondition_json), condition
        )
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_conditioned_pending_recovery_is_scoped_to_its_application_user(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            blocked_user = users.identities.create_user("Condition Owner")
            other_user = users.identities.create_user("Independent User")
            users.accounts.upsert_account(_account(blocked_user.id))
            users.accounts.upsert_account(_account(other_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=blocked_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            blocked_profile = _profile(blocked_user.id)
            SqliteCommittedMutationOutcomeStore(users.database).record(
                pending_mutation(
                    MutationIdentity("other-users-condition"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=blocked_user.id,
                operation_name="recreate_card",
                sync_job_id=recovery.id,
                postcondition=build_note_cards_postcondition(
                    blocked_profile,
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )
            repository = _Repository(app_user_id=other_user.id)

            receipt = _coordinator(users, other_user.id).preflight(repository)

        self.assertEqual(receipt.state, PreWriteSyncState.SYNCHRONIZED)
        self.assertEqual(repository.sync_calls, 1)

    def test_manual_account_job_remains_independent_from_mutation_recovery(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Manual Sync User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            manual = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.ACCOUNT,
            )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-with-manual-sync"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            jobs = {job.id: job for job in queue.list_jobs()}

        self.assertEqual(jobs[manual.id].status, "pending")
        self.assertEqual(jobs[manual.id].work_kind, AnkiUserSyncWorkKind.ACCOUNT)
        self.assertNotEqual(result.sync.sync_job_id, manual.id)
        self.assertEqual(
            jobs[result.sync.sync_job_id].work_kind,
            AnkiUserSyncWorkKind.MEDIA,
        )

    def test_success_uses_replacement_media_job_after_recovery_job_race(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Completed Recovery User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            raced_job_ids: list[str] = []

            def complete_recovery_job() -> None:
                recovery = next(
                    job
                    for job in queue.list_jobs()
                    if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                )
                queue.schedule_pending(
                    recovery,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                running = queue.claim_next()
                assert running is not None
                raced_job_ids.append(running.id)
                queue.complete_success(
                    running,
                    registration_payload_json='{"syncKey":"raced"}',
                )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(on_sync=complete_recovery_job)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-recovery-race"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            jobs = {job.id: job for job in queue.list_jobs()}
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-recovery-race"
            )
            assert outcome is not None

        self.assertNotEqual(result.sync.sync_job_id, raced_job_ids[0])
        self.assertEqual(jobs[raced_job_ids[0]].status, "succeeded")
        self.assertEqual(jobs[result.sync.sync_job_id].status, "pending")
        self.assertEqual(
            jobs[result.sync.sync_job_id].work_kind,
            AnkiUserSyncWorkKind.MEDIA,
        )
        self.assertEqual(outcome.sync_job_id, result.sync.sync_job_id)

    def test_blocked_sync_downgrades_to_pending_when_recovery_is_running(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Running Recovery User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            running_ids: list[str] = []

            def claim_recovery_job() -> None:
                recovery = next(
                    job
                    for job in queue.list_jobs()
                    if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                )
                queue.schedule_pending(
                    recovery,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                running = queue.claim_next()
                assert running is not None
                running_ids.append(running.id)

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(
                on_sync=claim_recovery_job,
                post_sync_error=_sync_error(AnkiSyncErrorCode.FULL_SYNC_REQUIRED),
            )
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-running-recovery"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-running-recovery"
            )
            assert outcome is not None
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.sync.state, PostWriteSyncState.PENDING)
        self.assertEqual(result.sync.sync_job_id, running_ids[0])
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, running_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_blocked_sync_is_synchronized_when_recovery_already_succeeded(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Succeeded Recovery User")
            users.accounts.upsert_account(_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            succeeded_ids: list[str] = []

            def complete_recovery_job() -> None:
                recovery = next(
                    job
                    for job in queue.list_jobs()
                    if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                )
                queue.schedule_pending(
                    recovery,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                running = queue.claim_next()
                assert running is not None
                succeeded_ids.append(running.id)
                queue.complete_success(
                    running,
                    registration_payload_json='{"syncKey":"recovered"}',
                )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(
                on_sync=complete_recovery_job,
                post_sync_error=_sync_error(AnkiSyncErrorCode.FULL_SYNC_REQUIRED),
            )
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-succeeded-recovery"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-succeeded-recovery"
            )
            assert outcome is not None
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(result.sync.state, PostWriteSyncState.SYNCHRONIZED)
        self.assertEqual(result.sync.sync_job_id, succeeded_ids[0])
        self.assertEqual(outcome.sync_state, "synchronized")
        self.assertEqual(outcome.sync_job_id, succeeded_ids[0])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "succeeded")

    def test_commit_finalization_failure_blocks_without_post_write_sync(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Tracking Failure User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=4,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-tracking-failure"),
                    pre_sync=pre_sync,
                ),
            )

            result = coordinator.complete(
                repository,
                intent,
            )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-tracking-failure"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(unit_of_work.calls, 4)
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.sync.state, PostWriteSyncState.BLOCKED)
        self.assertEqual(result.sync.error_code, "sync_tracking_unavailable")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.commit_state, "armed")
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")

    def test_arm_tracking_failure_blocks_before_the_first_write(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Untracked Intent User")
            users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=3,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            pre_sync = coordinator.preflight(repository)

            with self.assertRaises(PreWriteSyncRetryableError) as raised:
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-untracked-intent"),
                        pre_sync=pre_sync,
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-untracked-intent"
            )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(unit_of_work.calls, 4)
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(
            raised.exception.outcome.error_code,
            "sync_tracking_unavailable",
        )
        self.assertIsNone(outcome)
        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")

    def test_arm_rejects_credentials_changed_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Credential Rotation User")
            account = users.accounts.upsert_account(_account(app_user.id))
            repository = _Repository()
            coordinator = _coordinator(users, app_user.id)
            pre_sync = coordinator.preflight(repository)
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_payload_json='{"syncKey":"after"}',
                )
            )

            with self.assertRaises(PreWriteSyncBlockedError):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-after-credential-rotation"),
                        pre_sync=pre_sync,
                    ),
                )
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-after-credential-rotation"
            )

        self.assertEqual(repository.sync_calls, 1)
        self.assertIsNone(outcome)

    def test_arm_rejects_target_changed_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Target Rotation User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            target = users.targets.upsert_target(_target(app_user.id))
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=SqliteCanonicalUnitOfWorkFactory(users.database),
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
            )
            pre_sync = coordinator.preflight(repository)
            users.targets.upsert_target(replace(target, deck_name="Moved Deck"))

            with self.assertRaises(PreWriteSyncBlockedError):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-after-target-change"),
                        pre_sync=pre_sync,
                    ),
                )

        self.assertEqual(repository.sync_calls, 1)

    def test_arm_rejects_target_deleted_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Target Deletion User")
            users.accounts.upsert_account(_account(app_user.id))
            profile = _profile(app_user.id)
            users.targets.upsert_target(_target(app_user.id))
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=SqliteCanonicalUnitOfWorkFactory(users.database),
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository(
                operation=replace(
                    _operation(app_user.id),
                    profile_id=profile.profile_id,
                ),
                profile=profile,
            )
            pre_sync = coordinator.preflight(repository)
            users.targets.delete_targets((profile.profile_id,))

            with self.assertRaises(PreWriteSyncBlockedError):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-after-target-deletion"),
                        pre_sync=pre_sync,
                    ),
                )

        self.assertEqual(repository.sync_calls, 1)

    def test_finalization_failure_keeps_delayed_recovery_and_known_commit(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Finalization Failure User")
            users.accounts.upsert_account(_account(app_user.id))
            unit_of_work = _FailingNthUnitOfWorkFactory(
                SqliteCanonicalUnitOfWorkFactory(users.database),
                fail_on_call=5,
            )
            coordinator = DurableMutationSyncCoordinator(
                unit_of_work=unit_of_work,
                app_user_id=app_user.id,
                operation_name="test_mutation",
            )
            repository = _Repository()
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-finalize-failure"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            job = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()[0]
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-finalize-failure"
            )
            assert outcome is not None
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(unit_of_work.calls, 5)
        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(result.commit_state, MutationCommitState.COMMITTED)
        self.assertEqual(result.sync.state, PostWriteSyncState.MEDIA_PENDING)
        self.assertEqual(result.sync.error_code, "sync_tracking_unavailable")
        self.assertEqual(result.sync.sync_job_id, job.id)
        self.assertEqual(job.status, "pending")
        self.assertEqual(
            job.work_kind,
            AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )
        self.assertTrue(job.not_before_at)
        self.assertEqual(outcome.commit_state, "committed")
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, job.id)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_arm_insert_failure_blocks_before_write_without_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Initial Rollback User")
            users.accounts.upsert_account(_account(app_user.id))
            with users.database.connect() as connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_mutation_outcome_insert
                    BEFORE INSERT ON anki_mutation_outcomes
                    BEGIN
                        SELECT RAISE(ABORT, 'outcome insert rejected');
                    END
                    """
                )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository()
            pre_sync = coordinator.preflight(repository)
            with self.assertRaises(PreWriteSyncRetryableError):
                coordinator.arm(
                    repository,
                    armed_mutation(
                        MutationIdentity("mutation-insert-rollback"),
                        pre_sync=pre_sync,
                    ),
                )
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-insert-rollback"
            )

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(jobs, [])
        self.assertIsNone(outcome)

    def test_final_outcome_failure_rolls_back_media_transition(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Final Rollback User")
            users.accounts.upsert_account(_account(app_user.id))

            def reject_outcome_update() -> None:
                with users.database.connect() as connection:
                    connection.execute(
                        """
                        CREATE TRIGGER reject_mutation_outcome_update
                        BEFORE UPDATE ON anki_mutation_outcomes
                        BEGIN
                            SELECT RAISE(ABORT, 'outcome update rejected');
                        END
                            """
                    )

            coordinator = _coordinator(users, app_user.id)
            repository = _Repository(on_sync=reject_outcome_update)
            pre_sync = coordinator.preflight(repository)
            intent = coordinator.arm(
                repository,
                armed_mutation(
                    MutationIdentity("mutation-update-rollback"),
                    pre_sync=pre_sync,
                ),
            )
            result = coordinator.complete(
                repository,
                intent,
            )
            job = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()[0]
            outcome = SqliteCommittedMutationOutcomeStore(users.database).outcome_by_id(
                "mutation-update-rollback"
            )
            assert outcome is not None

        self.assertEqual(result.sync.state, PostWriteSyncState.MEDIA_PENDING)
        self.assertEqual(result.sync.error_code, "sync_tracking_unavailable")
        self.assertEqual(result.sync.sync_job_id, job.id)
        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertTrue(job.not_before_at)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.sync_job_id, job.id)


class _FailingUnitOfWorkFactory:
    def open(self):
        raise OSError("runtime database unavailable")


class _FailingNthUnitOfWorkFactory:
    def __init__(self, wrapped, *, fail_on_call: int) -> None:
        self.wrapped = wrapped
        self.fail_on_call = fail_on_call
        self.calls = 0

    def open(self):
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise OSError("runtime database unavailable")
        return self.wrapped.open()


def _claim_recovery_now(
    queue: SqliteAnkiUserSyncQueueRepository,
) -> AnkiUserSyncQueueJob:
    recovery = next(
        job
        for job in queue.list_jobs()
        if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
        and job.status == "pending"
    )
    queue.schedule_pending(
        recovery,
        work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        delay_seconds=0,
    )
    running = queue.claim_next()
    if running is None:
        raise AssertionError("recovery job was not claimable")
    return running


def _sync_error(code: AnkiSyncErrorCode) -> AnkiSyncError:
    return AnkiSyncError(
        job_id="sync-job",
        mode=AnkiSyncMode.COLLECTION,
        code=code,
        message=code.value,
        retryable=code is not AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
    )


def _ready_preflight() -> PreWriteSyncOutcome:
    return PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)


def _profile(app_user_id: int) -> StudyProfile:
    return StudyProfile(
        profile_id=f"target-{app_user_id}",
        display_name="Target",
        anki_runtime_id="primary",
        deck_name="Deck",
        model_name="Model",
        lookup_deck_name="Lookup",
        owner_user_id=app_user_id,
        is_default=True,
    )


def _target(app_user_id: int) -> StudyTarget:
    profile = _profile(app_user_id)
    return StudyTarget(
        target_id=profile.profile_id,
        app_user_id=app_user_id,
        anki_account_id=f"user-{app_user_id}",
        display_name=profile.display_name,
        source_language=profile.source_language,
        target_language=profile.target_language,
        language_pack_id=profile.language_pack_id,
        card_template_id=profile.card_template_id,
        deck_name=profile.deck_name,
        lookup_deck_name=profile.lookup_deck_name,
        model_name=profile.model_name,
        enabled=True,
        default_for_language=profile.is_default,
        guild_id=profile.guild_id,
        channel_id=profile.channel_id,
        created_at="",
        updated_at="",
    )


def _postcondition_note_row() -> dict:
    return {
        "noteId": 7,
        "modelName": "Model",
        "fields": {
            "NoteKey": {"value": "note-key"},
            "Definition": {"value": "definition"},
        },
        "cards": [70],
    }


if __name__ == "__main__":
    unittest.main()
