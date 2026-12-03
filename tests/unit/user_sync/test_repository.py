"""Tests for canonical user-sync queue persistence invariants."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.helpers.canonical_users import canonical_user_adapters

from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.user_sync.models import (
    AnkiUserSyncFailure,
    AnkiUserSyncLeaseLostError,
    AnkiUserSyncWaitReason,
    AnkiUserSyncWorkKind,
)
from anki_builder_app.user_sync.mutation_outcome_repository import (
    SqliteCommittedMutationOutcomeStore,
)
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.users import AnkiAccount, AnkiRuntime


class SyncQueueMaintenanceFenceTests(unittest.TestCase):
    def test_media_reconciliation_reads_only_matching_owner_kind_and_status(self):
        with TemporaryDirectory() as directory:
            users = canonical_user_adapters(Path(directory) / "profiles.sqlite3")
            owner = users.identities.create_user("Owner")
            other = users.identities.create_user("Other")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            self.assertFalse(queue.has_media_job_for_reconciliation(owner.id))
            for status in ("pending", "running", "succeeded", "failed", "superseded", "cancelled"):
                for user_id, kind in ((owner.id, "media"), (other.id, "media"), (owner.id, "account")):
                    with self.subTest(status=status, owner=user_id == owner.id, kind=kind):
                        connection = users.database.connect()
                        try:
                            connection.execute("DELETE FROM anki_user_sync_queue")
                            connection.execute(
                                "INSERT INTO anki_user_sync_queue "
                                "(id, app_user_id, status, work_kind, created_at, updated_at) "
                                "VALUES ('job', ?, ?, ?, '2026-01-01', '2026-01-01')",
                                (user_id, status, kind),
                            )
                            connection.commit()
                            # The query must work in an existing read-only transaction;
                            # it must not reconcile leases or otherwise mutate the queue.
                            connection.execute("PRAGMA query_only = ON")
                            reader = SqliteAnkiUserSyncQueueRepository(users.database, connection)
                            expected = user_id == owner.id and kind == "media" and status in {
                                "pending", "running", "succeeded", "failed",
                            }
                            self.assertEqual(reader.has_media_job_for_reconciliation(owner.id), expected)
                        finally:
                            connection.close()

    def test_media_continuation_full_sync_requirement_blocks_collection(self):
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            user = users.identities.create_user("Media discovers conflict")
            users.accounts.upsert_account(_registered_account(user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=user.id, work_kind=AnkiUserSyncWorkKind.MEDIA)
            job = queue.claim_next()
            queue.complete_failure(job, AnkiUserSyncFailure(
                message="full sync required", error_code="full_sync_required",
                error_type="AnkiSyncError", retryable=False,
            ))
            account = users.accounts.account_for_user(user.id)
            self.assertEqual(account.sync_status, "blocked")
            self.assertEqual(account.last_successful_sync_at, "")

    def test_media_completion_preserves_collection_block_and_success_timestamp(self):
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            user = users.identities.create_user("Blocked collection")
            users.accounts.upsert_account(_registered_account(user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.project_collection_result(user.id, status="succeeded")
            successful = users.accounts.account_for_user(user.id)
            self.assertTrue(successful.last_successful_sync_at)
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE anki_accounts SET last_successful_sync_at='2026-01-01' WHERE app_user_id=?",
                    (user.id,),
                )
            successful = users.accounts.account_for_user(user.id)
            queue.enqueue(app_user_id=user.id, work_kind=AnkiUserSyncWorkKind.MEDIA)
            media = queue.claim_next()
            queue.project_collection_result(user.id, status="blocked", error="full sync required")
            queue.complete_success(media, registration_payload_json=None)
            blocked = users.accounts.account_for_user(user.id)
            self.assertEqual(blocked.sync_status, "blocked")
            self.assertEqual(blocked.last_sync_error, "full sync required")
            self.assertEqual(blocked.last_successful_sync_at, successful.last_successful_sync_at)
            queue.project_collection_result(user.id, status="succeeded")
            self.assertEqual(users.accounts.account_for_user(user.id).sync_status, "succeeded")

    def test_full_sync_failure_is_blocked_after_one_attempt_and_other_user_runs(self):
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            first = users.identities.create_user("Blocked")
            other = users.identities.create_user("Unaffected")
            for user in (first, other):
                users.accounts.upsert_account(_registered_account(user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=first.id)
            job = queue.claim_next()
            queue.complete_failure(job, AnkiUserSyncFailure(
                message="full sync required", error_code="full_sync_required",
                error_type="AnkiSyncError", retryable=False,
            ))
            account = users.accounts.account_for_user(first.id)
            self.assertEqual(account.sync_status, "blocked")
            self.assertEqual(account.last_successful_sync_at, "")
            self.assertEqual(queue.list_jobs()[0].attempts, 1)
            queue.enqueue(app_user_id=other.id)
            self.assertEqual(queue.claim_next().app_user_id, other.id)

    def test_claims_at_most_one_job_per_runtime_while_other_runtime_progresses(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            users.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime_id="recovery-destination",
                    display_name="Large Runtime",
                    anki_connect_url="http://recovery-anki.example:8765",
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )
            primary_one = users.identities.create_user("Primary One")
            primary_two = users.identities.create_user("Primary Two")
            large = users.identities.create_user("Large Runtime")
            users.accounts.upsert_account(
                _registered_account(primary_one.id, runtime_id="primary")
            )
            users.accounts.upsert_account(
                _registered_account(primary_two.id, runtime_id="primary")
            )
            users.accounts.upsert_account(
                _registered_account(large.id, runtime_id="recovery-destination")
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=primary_one.id)
            queue.enqueue(app_user_id=primary_two.id)
            queue.enqueue(app_user_id=large.id)

            first = queue.claim_next()
            second = queue.claim_next()
            third_while_both_runtimes_active = queue.claim_next()

            self.assertIsNotNone(first)
            self.assertIsNotNone(second)
            assert first is not None and second is not None
            runtime_by_user = {
                primary_one.id: "primary",
                primary_two.id: "primary",
                large.id: "recovery-destination",
            }
            self.assertNotEqual(
                runtime_by_user[first.app_user_id],
                runtime_by_user[second.app_user_id],
            )
            self.assertIsNone(third_while_both_runtimes_active)

            primary_claim = (
                first
                if runtime_by_user[first.app_user_id] == "primary"
                else second
            )
            queue.complete_success(
                primary_claim,
                registration_payload_json=None,
            )
            next_primary = queue.claim_next()

        self.assertIsNotNone(next_primary)
        assert next_primary is not None
        self.assertEqual(runtime_by_user[next_primary.app_user_id], "primary")

    def test_foreground_recovery_reconciliation_preserves_user_ownership(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            owner = users.identities.create_user("Recovery Owner")
            other = users.identities.create_user("Other Recovery User")
            users.accounts.upsert_account(_registered_account(owner.id))
            users.accounts.upsert_account(_registered_account(other.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=owner.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("owned-recovery-mutation"),
                    pre_sync=PreWriteSyncOutcome(
                        PreWriteSyncState.SYNCHRONIZED
                    ),
                ),
                app_user_id=owner.id,
                operation_name="recreate_card",
                sync_job_id=recovery.id,
            )

            with self.assertRaisesRegex(PermissionError, "another user"):
                queue.reconcile_foreground_pending(
                    replace(recovery, app_user_id=other.id),
                    mutation_id="owned-recovery-mutation",
                    operation_name="recreate_card",
                    error_code="postcondition_verification_pending",
                    error_type="TimeoutError",
                    error_text="verification unavailable",
                )
            persisted_job = {job.id: job for job in queue.list_jobs()}[recovery.id]
            outcome = outcomes.outcome_by_id("owned-recovery-mutation")
            other_account = users.accounts.account_for_user(other.id)

        self.assertEqual(persisted_job.app_user_id, owner.id)
        self.assertEqual(persisted_job.status, "pending")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.app_user_id, owner.id)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertIsNotNone(other_account)
        self.assertEqual(other_account.sync_status, "idle")

    def test_foreground_projection_cannot_bypass_conditioned_recovery(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Conditioned Projection")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("conditioned-projection"),
                    pre_sync=PreWriteSyncOutcome(
                        PreWriteSyncState.SYNCHRONIZED
                    ),
                ),
                app_user_id=app_user.id,
                operation_name="recreate_card",
                sync_job_id=recovery.id,
                postcondition=build_note_cards_postcondition(
                    _profile(app_user.id),
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )

            with self.assertRaisesRegex(
                RuntimeError,
                "requires worker postcondition verification",
            ):
                queue.project_collection_result(
                    app_user.id,
                    status="succeeded",
                )

            job = {item.id: item for item in queue.list_jobs()}[recovery.id]
            outcome = outcomes.outcome_by_id("conditioned-projection")

        self.assertEqual(job.status, "pending")
        self.assertEqual(job.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "pending")

    def test_foreground_projection_rejects_orphaned_conditioned_outcome(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Orphaned Condition")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("orphaned-conditioned-projection"),
                    pre_sync=PreWriteSyncOutcome(
                        PreWriteSyncState.SYNCHRONIZED
                    ),
                ),
                app_user_id=app_user.id,
                operation_name="recreate_card",
                sync_job_id="missing-recovery-job",
                postcondition=build_note_cards_postcondition(
                    _profile(app_user.id),
                    note_key_field="NoteKey",
                    targets=((7, "note-key", True, {"Definition": "definition"}),),
                ),
            )

            with self.assertRaisesRegex(
                RuntimeError,
                "requires worker postcondition verification",
            ):
                queue.project_collection_result(
                    app_user.id,
                    status="succeeded",
                )

            outcome = outcomes.outcome_by_id(
                "orphaned-conditioned-projection"
            )
            account = users.accounts.account_for_user(app_user.id)

        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "idle")

    def test_queue_projection_preserves_operation_owned_maintenance_marker(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Maintenance Projection")
            registered = users.accounts.upsert_account(
                _registered_account(app_user.id)
            )
            owner = "maintenance:profile_recovery:operation-123"
            users.accounts.upsert_account(
                replace(
                    registered,
                    registration_status="maintenance",
                    sync_status=owner,
                    last_sync_error="operation owns the account",
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            job = queue.enqueue(app_user_id=app_user.id, profile_count=1)
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(job.status, "pending")
        self.assertIsNotNone(account)
        self.assertEqual(account.registration_status, "maintenance")
        self.assertEqual(account.sync_status, owner)
        self.assertEqual(account.last_sync_error, "operation owns the account")

    def test_registered_enqueue_and_worker_completion_project_normally(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Normal Projection")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            queue.enqueue(
                app_user_id=app_user.id,
                profile_count=1,
                require_registered=True,
            )
            pending_account = users.accounts.account_for_user(app_user.id)
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            queue.complete_success(claimed, registration_payload_json=None)
            completed_account = users.accounts.account_for_user(app_user.id)

        self.assertIsNotNone(pending_account)
        self.assertEqual(pending_account.registration_status, "registered")
        self.assertEqual(pending_account.sync_status, "pending")
        self.assertIsNotNone(completed_account)
        self.assertEqual(completed_account.registration_status, "registered")
        self.assertEqual(completed_account.sync_status, "succeeded")


class SyncQueueWaitingTests(unittest.TestCase):
    def setUp(self) -> None:
        clock = patch("anki_builder_app.user_sync.repository.datetime", _FixedClock)
        clock.start()
        self.addCleanup(clock.stop)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.users = canonical_user_adapters(Path(temporary.name) / "profiles.sqlite3")
        self.owner = self.users.identities.create_user("Waiting Owner")
        self.other = self.users.identities.create_user("Other Waiting Owner")
        for user in (self.owner, self.other):
            self.users.accounts.upsert_account(_registered_account(user.id))
        self.queue = SqliteAnkiUserSyncQueueRepository(self.users.database)
        self.outcomes = SqliteCommittedMutationOutcomeStore(self.users.database)

    def test_wait_preserves_prior_failures_and_yields_to_other_due_work(self) -> None:
        queued = self.queue.enqueue(app_user_id=self.owner.id)
        claimed = self.queue.claim_next()
        failed = self.queue.complete_failure(
            claimed,
            AnkiUserSyncFailure(
                message="temporary sync failure",
                error_code="unavailable",
                error_type="AnkiSyncError",
                retryable=True,
            ),
        )
        self.assertEqual(failed.attempts, 1)
        self._make_due(queued.id)
        second_claim = self.queue.claim_next()
        self.assertEqual(second_claim.attempts, 2)
        other_job = self.queue.enqueue(app_user_id=self.other.id)

        waiting = self.queue.defer_waiting(
            second_claim,
            reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
        )

        self.assertEqual(waiting.status, "pending")
        self.assertEqual(waiting.attempts, 1)
        self.assertEqual(waiting.work_kind, AnkiUserSyncWorkKind.ACCOUNT)
        self.assertEqual(waiting.lease_token, "")
        self.assertEqual(waiting.lease_expires_at, "")
        self.assertEqual(waiting.finished_at, "")
        self.assertIn("synchronization has not started", waiting.error_text)
        delay = datetime.fromisoformat(waiting.not_before_at) - datetime.fromisoformat(
            waiting.updated_at
        )
        self.assertEqual(delay.total_seconds(), 15)
        claimed_other = self.queue.claim_next()
        self.assertEqual(claimed_other.id, other_job.id)
        self.queue.complete_success(claimed_other, registration_payload_json=None)
        self.assertIsNone(self.queue.claim_next())
        self._make_due(queued.id)
        resumed = self.queue.claim_next()
        self.assertEqual(resumed.id, queued.id)
        self.assertEqual(resumed.attempts, 2)

    def test_wait_coalesces_followup_without_advancing_mutation_evidence(self) -> None:
        original = self.queue.enqueue(
            app_user_id=self.owner.id,
            work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )
        claimed = self.queue.claim_next()
        followup = self.queue.enqueue(
            app_user_id=self.owner.id,
            work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )
        for name, job in (("original", original), ("followup", followup)):
            self.outcomes.record(
                pending_mutation(
                    MutationIdentity(name),
                    pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
                ),
                app_user_id=self.owner.id,
                operation_name="add_card",
                sync_job_id=job.id,
                postcondition=build_note_cards_postcondition(
                    _profile(self.owner.id),
                    note_key_field="NoteKey",
                    targets=((7, name, True, {"Definition": name}),),
                ),
            )
        before_original = self.outcomes.outcome_by_id("original")
        before_followup = self.outcomes.outcome_by_id("followup")

        waiting = self.queue.defer_waiting(
            claimed,
            reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
        )

        jobs = {job.id: job for job in self.queue.list_jobs()}
        self.assertEqual(waiting.work_kind, AnkiUserSyncWorkKind.MUTATION_RECOVERY)
        self.assertEqual(waiting.attempts, 0)
        self.assertEqual(jobs[followup.id].status, "superseded")
        self.assertEqual(self.outcomes.outcome_by_id("original"), before_original)
        self.assertEqual(
            self.outcomes.outcome_by_id("followup"),
            replace(before_followup, sync_job_id=original.id),
        )

    def test_media_admission_wait_keeps_media_pending_evidence(self) -> None:
        queued = self.queue.enqueue(
            app_user_id=self.owner.id,
            work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )
        self.outcomes.record(
            pending_mutation(
                MutationIdentity("media-mutation"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
            app_user_id=self.owner.id,
            operation_name="add_card",
            sync_job_id=queued.id,
        )
        self.queue.defer(
            self.queue.claim_next(),
            delay_seconds=15,
            registration_payload_json='{"syncKey":"after-collection"}',
            work_kind=AnkiUserSyncWorkKind.MEDIA,
        )
        before = self.outcomes.outcome_by_id("media-mutation")
        account = self.users.accounts.upsert_account(
            replace(
                self.users.accounts.account_for_user(self.owner.id),
                last_sync_at="2000-01-01T00:00:00+00:00",
            )
        )
        self._make_due(queued.id)

        waiting = self.queue.defer_waiting(
            self.queue.claim_next(),
            reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
        )

        observed = self.users.accounts.account_for_user(self.owner.id)
        self.assertEqual(waiting.work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertEqual(self.outcomes.outcome_by_id("media-mutation"), before)
        self.assertEqual(observed.sync_status, "media_pending")
        self.assertEqual(observed.registration_payload_json, account.registration_payload_json)
        self.assertEqual(observed.last_sync_at, account.last_sync_at)

    def test_wait_rejects_wrong_or_expired_ownership_without_changes(self) -> None:
        self.queue.enqueue(app_user_id=self.owner.id)
        claimed = self.queue.claim_next()
        for changed in (
            replace(claimed, lease_token="stale-lease"),
            replace(claimed, app_user_id=self.other.id),
            replace(claimed, work_kind=AnkiUserSyncWorkKind.MEDIA),
        ):
            with self.subTest(claim=changed):
                with self.assertRaises(AnkiUserSyncLeaseLostError):
                    self.queue.defer_waiting(
                        changed,
                        reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
                    )
                self.assertEqual(self.queue.list_jobs(), [claimed])
        with self.users.database.connect() as connection:
            connection.execute(
                "UPDATE anki_user_sync_queue SET lease_expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", claimed.id),
            )
        before = self.queue.list_jobs()
        with self.assertRaises(AnkiUserSyncLeaseLostError):
            self.queue.defer_waiting(
                claimed,
                reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
            )
        self.assertEqual(self.queue.list_jobs(), before)

    def test_wait_rejects_operator_only_recovery_and_untyped_reasons(self) -> None:
        self.queue.enqueue(app_user_id=self.owner.id)
        claimed = self.queue.claim_next()
        with self.assertRaisesRegex(ValueError, "server-download recovery"):
            self.queue.defer_waiting(
                replace(claimed, work_kind=AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY),
                reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
            )
        with self.assertRaises(TypeError):
            self.queue.defer_waiting(claimed, reason="runtime_busy")
        self.assertEqual(self.queue.list_jobs(), [claimed])

    def test_wait_rolls_back_lease_and_coalescing_if_projection_fails(self) -> None:
        self.queue.enqueue(app_user_id=self.owner.id)
        claimed = self.queue.claim_next()
        self.queue.enqueue(app_user_id=self.owner.id)
        before = self.queue.list_jobs()
        with self.users.database.connect() as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_wait_projection
                BEFORE UPDATE OF sync_status ON anki_accounts
                BEGIN
                    SELECT RAISE(ABORT, 'projection rejected');
                END
                """
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "projection rejected"):
            self.queue.defer_waiting(
                claimed,
                reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
            )
        self.assertEqual(self.queue.list_jobs(), before)

    def _make_due(self, job_id: str) -> None:
        with self.users.database.connect() as connection:
            connection.execute(
                "UPDATE anki_user_sync_queue SET not_before_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", job_id),
            )


class _FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        now = datetime(2030, 1, 1, tzinfo=UTC)
        return now if tz is None else now.astimezone(tz)


def _registered_account(
    app_user_id: int,
    *,
    runtime_id: str = "primary",
) -> AnkiAccount:
    return AnkiAccount(
        account_id=f"user-{app_user_id}",
        app_user_id=app_user_id,
        display_label="Registered User",
        anki_runtime_id=runtime_id,
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json='{"syncKey":"persisted-key"}',
        created_at="",
        updated_at="",
    )


def _profile(app_user_id: int) -> StudyProfile:
    return StudyProfile(
        profile_id=f"target-{app_user_id}",
        display_name="Target",
        anki_runtime_id="primary",
        deck_name="Deck",
        model_name="Model",
        owner_user_id=app_user_id,
    )


if __name__ == "__main__":
    unittest.main()
