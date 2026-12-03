"""Tests for user-level AnkiWeb account sync services."""

from __future__ import annotations

from tests.helpers.canonical_users import (
    CanonicalDatabaseTemplate,
    CanonicalUserAdapters,
    canonical_user_adapters,
)

import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from anki_builder_app.anki_runtime import (
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
    ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
    AnkiOperationPriority,
)
from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.errors import AnkiBusyError
from anki_builder_app.anki_runtime.models import AnkiSyncErrorCode, AnkiSyncMode
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    armed_mutation,
    pending_mutation,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    build_note_cards_postcondition,
)
from anki_builder_app.user_sync.models import (
    MEDIA_SYNC_SLICE_SECONDS,
    SYNC_ACTION_TIMEOUT_SECONDS,
    AnkiUserSyncLeaseLostError,
    AnkiUserSyncFailure,
    AnkiUserSyncQueueJob,
    AnkiUserSyncWorkKind,
    PendingCancellationState,
)
from anki_builder_app.user_sync.repository import (
    SqliteAnkiUserSyncQueueRepository,
)
from anki_builder_app.user_sync.mutation_outcome_repository import (
    SqliteCommittedMutationOutcomeStore,
)
from anki_builder_app.user_sync.account_sync import AnkiAccountSyncService
from anki_builder_app.user_sync.worker import (
    AnkiUserSyncWorkerService,
    _operation_name_for_work_kind,
)
from anki_builder_app.user_sync.workflow import AnkiUserSyncWorkflow
from anki_builder_app.deck_content.templates import (
    CardTemplateRegistry,
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.note_types import (
    default_anki_note_type_registry,
)
from anki_builder_app.libs.anki_connect.fake_client import FakeAnkiConnectClient
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.users import AnkiAccount
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.sync_queue_leases import LEASE_EXPIRED_ERROR


class AnkiUserSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.database_template = CanonicalDatabaseTemplate(cls)

    """Verify user account, queue, migration, and worker behavior."""

    def test_persistence_repositories_require_explicit_paths(self) -> None:
        with self.assertRaises(TypeError):
            canonical_user_adapters()
        with self.assertRaises(TypeError):
            SqliteAnkiUserSyncQueueRepository()

    def test_sync_failure_requires_nonempty_message_and_type(self) -> None:
        with self.assertRaisesRegex(ValueError, "message is required"):
            AnkiUserSyncFailure(
                message=" ",
                error_code="temporary",
                error_type="TimeoutError",
                retryable=True,
            )
        with self.assertRaisesRegex(ValueError, "type is required"):
            AnkiUserSyncFailure(
                message="temporary failure",
                error_code="temporary",
                error_type=" ",
                retryable=True,
            )

        failure = AnkiUserSyncFailure(
            message="  temporary failure  ",
            error_code=" timeout ",
            error_type=" TimeoutError ",
            retryable=True,
        )

        self.assertEqual(failure.message, "temporary failure")
        self.assertEqual(failure.error_code, "timeout")
        self.assertEqual(failure.error_type, "TimeoutError")

    def test_account_repository_saves_sync_state_and_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)

            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Test Account",
                sync_state={"syncKey": "secret", "hostNum": 4},
            )
            users.accounts.record_account_sync_result(_app_user_id(users, 123), "failed", "boom")
            updated = _account_for_discord(users, 123)
            app_user_id = _app_user_id(users, 123)

        self.assertEqual(account.app_user_id, app_user_id)
        self.assertEqual(
            account.registration_payload, {"hostNum": 4, "syncKey": "secret"}
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated.sync_status, "failed")
        self.assertEqual(updated.last_sync_error, "boom")

    def test_workflow_resolves_canonical_registration_before_queueing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            workflow = AnkiUserSyncWorkflow(
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
            )

            with self.assertRaisesRegex(LookupError, "registration is required"):
                workflow.enqueue_for_user(123)

            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Sync User",
                sync_state={"syncKey": "before"},
            )
            app_user_id = _app_user_id(users, 123)
            job = workflow.enqueue_for_user(app_user_id)

        self.assertEqual(job.app_user_id, app_user_id)
        self.assertEqual(job.profile_count, 1)
        self.assertEqual(job.status, "pending")

    def test_worker_fails_queue_job_without_canonical_account(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            app_user = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "999",
                "Unregistered User",
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, profile_count=1, max_attempts=1)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(CardTemplateRegistry({}))
                ),
                gateway=_Gateway(RecordingClient),
            )

            processed = worker.run_once()

        self.assertEqual(processed[0].status, "failed")
        self.assertIn("registered Anki account not found", processed[0].error_text)

    def test_worker_batch_does_not_reclaim_its_own_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Retry Batch User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, max_attempts=3)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=users.profile_repository(),
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(CardTemplateRegistry({}))
                ),
                gateway=_Gateway(RecordingClient),
            )

            processed = worker.run_once(max_jobs=3)
            persisted = queue.list_jobs()[0]

        self.assertEqual(len(processed), 1)
        self.assertEqual(persisted.status, "pending")
        self.assertEqual(persisted.attempts, 1)
        self.assertTrue(persisted.not_before_at)

    def test_busy_admission_waits_without_spending_execution_attempts(self) -> None:
        for registration_status in ("registered", "syncing"):
            with self.subTest(registration_status=registration_status):
                RecordingClient.calls = []
                RecordingClient.timeouts = []
                with tempfile.TemporaryDirectory() as temp_dir:
                    users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
                    profiles = users.profile_repository()
                    profiles.upsert_profile(
                        _profile("waiting-user", 123, language_pack_id="chinese")
                    )
                    account = _register_account(
                        users,
                        discord_user_id=123,
                        display_label="Waiting User",
                        sync_state={"syncKey": "before"},
                    )
                    queue = SqliteAnkiUserSyncQueueRepository(users.database)
                    queued = queue.enqueue(app_user_id=account.app_user_id)
                    account = users.accounts.upsert_account(
                        replace(
                            users.accounts.account_for_user(account.app_user_id),
                            registration_status=registration_status,
                            last_sync_at="2000-01-01T00:00:00+00:00",
                        )
                    )
                    gateway = _AdmissionBusyGateway(RecordingClient, busy_count=4)
                    worker = AnkiUserSyncWorkerService(
                        identities=users.identities,
                        accounts=users.accounts,
                        profiles=profiles,
                        queue=queue,
                        account_sync=AnkiAccountSyncService(
                            _provisioner(
                                CardTemplateRegistry(
                                    {"chinese-vocab-v1": ChineseVocabTemplate()}
                                )
                            )
                        ),
                        gateway=gateway,
                    )
                    for _attempt in range(4):
                        processed = worker.run_once(max_jobs=3)
                        self.assertEqual(len(processed), 1)
                        waiting = processed[0]
                        self.assertEqual(waiting.id, queued.id)
                        self.assertEqual(waiting.status, "pending")
                        self.assertEqual(waiting.attempts, 0)
                        self.assertTrue(waiting.not_before_at)
                        self.assertEqual(worker.run_once(), ())
                        observed = users.accounts.account_for_user(account.app_user_id)
                        self.assertEqual(observed.registration_status, registration_status)
                        self.assertEqual(observed.last_sync_at, account.last_sync_at)
                        self.assertEqual(observed.registration_payload, account.registration_payload)
                        self.assertEqual(observed.sync_status, "pending")
                        self.assertEqual(RecordingClient.calls, [])
                        _make_job_due(users.database.path, queued.id)

                    completed = worker.run_once()[0]
                    observed = users.accounts.account_for_user(account.app_user_id)

                self.assertEqual(completed.status, "succeeded")
                self.assertEqual(completed.attempts, 1)
                self.assertEqual(observed.registration_status, "registered")
                self.assertEqual(gateway.admission_attempts, 5)

    def test_busy_after_admission_still_consumes_an_execution_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("busy-after-admission", 123, language_pack_id="chinese")
            )
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Admitted User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=account.app_user_id, max_attempts=1)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=_BusyAccountSync(),
                gateway=_Gateway(RecordingClient),
            )

            failed = worker.run_once()[0]

        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.attempts, 1)

    def test_worker_uses_exact_operation_name_for_each_typed_work_kind(
        self,
    ) -> None:
        self.assertEqual(
            (
                ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
                ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
                ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
            ),
            (
                "anki_user_sync_account",
                "anki_user_sync_mutation_recovery",
                "anki_user_sync_media",
            ),
        )
        expected = {
            AnkiUserSyncWorkKind.ACCOUNT: ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
            AnkiUserSyncWorkKind.MUTATION_RECOVERY: (
                ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME
            ),
            AnkiUserSyncWorkKind.MEDIA: ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
        }

        self.assertEqual(
            {
                work_kind: _operation_name_for_work_kind(work_kind)
                for work_kind in expected
            },
            expected,
        )
        with self.assertRaisesRegex(ValueError, "unsupported Anki user sync"):
            _operation_name_for_work_kind(
                AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
            )
        with self.assertRaisesRegex(ValueError, "unsupported Anki user sync"):
            _operation_name_for_work_kind(
                "server_download_recovery"  # type: ignore[arg-type]
            )

    def test_worker_fails_closed_if_queue_returns_operator_only_recovery(
        self,
    ) -> None:
        job = _claimed_server_download_recovery_job()
        worker, queue, gateway = _server_download_recovery_worker(job)

        with self.assertRaisesRegex(RuntimeError, "operator-only"):
            worker.run_once()

        self.assertTrue(queue.claimed)
        self.assertEqual(queue.job, job)
        self.assertEqual(gateway.contexts, [])

    def test_worker_does_not_delegate_string_lookalike_recovery_kind(self) -> None:
        job = replace(
            _claimed_server_download_recovery_job(),
            work_kind="server_download_recovery",  # type: ignore[arg-type]
        )
        worker, queue, gateway = _server_download_recovery_worker(job)

        with self.assertRaisesRegex(ValueError, "unsupported Anki user sync"):
            worker.run_once()

        self.assertTrue(queue.claimed)
        self.assertEqual(gateway.contexts, [])

    def test_queue_deduplicates_and_retries_by_application_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Queue User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            first = queue.enqueue(
                app_user_id=app_user.id, profile_count=1, max_attempts=2
            )
            duplicate = queue.enqueue(app_user_id=app_user.id, profile_count=3)
            first_attempt = queue.claim_next()
            retry = queue.complete_failure(
                first_attempt,
                _failure("temporary failure"),
            )
            unavailable = queue.claim_next()
            _make_job_due(users.database.path, retry.id)
            second_attempt = queue.claim_next()
            failed = queue.complete_failure(
                second_attempt,
                _failure("permanent failure"),
            )
            queue.delete_for_user(app_user.id)
            remaining = queue.list_jobs()

        self.assertEqual(duplicate.id, first.id)
        self.assertEqual(duplicate.profile_count, 3)
        self.assertEqual(first_attempt.attempts, 1)
        self.assertEqual(retry.status, "pending")
        self.assertTrue(retry.not_before_at)
        self.assertIsNone(unavailable)
        self.assertEqual(second_attempt.attempts, 2)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error_text, "permanent failure")
        self.assertTrue(failed.finished_at)
        self.assertEqual(remaining, [])

    def test_enqueue_detects_pending_job_changed_during_coalescing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Enqueue Race User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(app_user_id=app_user.id)
            with users.database.connect() as connection:
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_pending_during_enqueue
                    BEFORE UPDATE OF profile_count ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )

            with self.assertRaisesRegex(
                AnkiUserSyncLeaseLostError,
                "changed during enqueue",
            ):
                queue.enqueue(app_user_id=app_user.id, profile_count=2)
            persisted = queue.list_jobs()[0]

        self.assertEqual(persisted.id, queued.id)

    def test_claim_detects_pending_job_deleted_by_a_racing_writer(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Claim Race User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(app_user_id=app_user.id)
            with users.database.connect() as connection:
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_pending_during_claim
                    BEFORE UPDATE OF status ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}' AND NEW.status = 'running'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )

            with self.assertRaisesRegex(
                AnkiUserSyncLeaseLostError,
                "claim was lost",
            ):
                queue.claim_next()

            persisted = queue.list_jobs()[0]

        self.assertEqual(persisted.status, "pending")

    def test_schedule_and_cancel_report_pending_job_races(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Pending Race User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(app_user_id=app_user.id)
            missing = queue.cancel_pending(
                replace(queued, id="missing-job"),
                error="blocked",
            )
            self.assertIs(missing.state, PendingCancellationState.MISSING)
            self.assertIsNone(missing.observed_job)
            self.assertEqual(missing.authoritative_job.id, queued.id)

            with users.database.connect() as connection:
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_pending_during_schedule
                    BEFORE UPDATE OF work_kind ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )
            with self.assertRaisesRegex(
                AnkiUserSyncLeaseLostError,
                "changed during scheduling",
            ):
                queue.schedule_pending(
                    queued,
                    work_kind=AnkiUserSyncWorkKind.MEDIA,
                    delay_seconds=0,
                )

            with users.database.connect() as connection:
                connection.execute("DROP TRIGGER delete_pending_during_schedule")
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_scheduled_before_readback
                    AFTER UPDATE OF work_kind ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )
            with self.assertRaisesRegex(
                LookupError,
                "was not persisted",
            ):
                queue.schedule_pending(
                    queued,
                    work_kind=AnkiUserSyncWorkKind.MEDIA,
                    delay_seconds=0,
                )

            with users.database.connect() as connection:
                connection.execute("DROP TRIGGER delete_scheduled_before_readback")
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_pending_during_cancel
                    BEFORE UPDATE OF status ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}' AND NEW.status = 'failed'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )
            with self.assertRaisesRegex(
                AnkiUserSyncLeaseLostError,
                "no longer pending",
            ):
                queue.cancel_pending(queued, error="blocked")

            with users.database.connect() as connection:
                connection.execute("DROP TRIGGER delete_pending_during_cancel")
                connection.execute(
                    f"""
                    CREATE TRIGGER delete_cancelled_before_readback
                    AFTER UPDATE OF status ON anki_user_sync_queue
                    WHEN OLD.id = '{queued.id}' AND NEW.status = 'failed'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )
            with self.assertRaisesRegex(LookupError, "job not found"):
                queue.cancel_pending(queued, error="blocked")

            persisted = queue.list_jobs()[0]

        self.assertEqual(persisted.status, "pending")

    def test_queue_does_not_claim_or_consume_attempts_during_maintenance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Maintenance User",
                sync_state={"syncKey": "secret"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            job = queue.enqueue(app_user_id=account.app_user_id, max_attempts=3)
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="maintenance",
                    sync_status="maintenance",
                )
            )

            unavailable = queue.claim_next()
            during_maintenance = {item.id: item for item in queue.list_jobs()}[job.id]
            projected = users.accounts.account_by_id(account.account_id)

            self.assertIsNone(unavailable)
            self.assertEqual(during_maintenance.status, "pending")
            self.assertEqual(during_maintenance.attempts, 0)
            self.assertIsNotNone(projected)
            self.assertEqual(projected.sync_status, "maintenance")

            users.accounts.upsert_account(
                replace(
                    projected,
                    registration_status="registered",
                    sync_status="pending",
                )
            )
            claimed = queue.claim_next()

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.id, job.id)
        self.assertEqual(claimed.attempts, 1)

    def test_queue_coalesces_account_recovery_and_media_independently(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Media Queue User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            account = queue.enqueue(app_user_id=app_user.id)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            media = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            duplicate_media = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )

        self.assertEqual(len({account.id, recovery.id, media.id}), 3)
        self.assertEqual(duplicate_media.id, media.id)
        self.assertEqual(account.work_kind, AnkiUserSyncWorkKind.ACCOUNT)
        self.assertEqual(
            recovery.work_kind,
            AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        )
        self.assertEqual(media.work_kind, AnkiUserSyncWorkKind.MEDIA)

    def test_unfinished_mutation_recovery_query_is_scoped_by_user_and_kind(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            protected_user = users.identities.create_user("Protected Recovery User")
            other_user = users.identities.create_user("Other Recovery User")
            users.accounts.upsert_account(_registered_account(protected_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=protected_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            queue.enqueue(
                app_user_id=other_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )

            before = queue.has_unfinished_mutation_recovery(protected_user.id)
            queue.delete_for_user(protected_user.id)
            queue.delete_for_user(other_user.id)
            recovery = queue.enqueue(
                app_user_id=protected_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            pending = queue.has_unfinished_mutation_recovery(protected_user.id)
            running = queue.claim_next()
            assert running is not None
            self.assertEqual(running.id, recovery.id)
            claimed = queue.has_unfinished_mutation_recovery(protected_user.id)
            queue.complete_success(running, registration_payload_json=None)
            completed = queue.has_unfinished_mutation_recovery(protected_user.id)

        self.assertFalse(before)
        self.assertTrue(pending)
        self.assertTrue(claimed)
        self.assertFalse(completed)

    def test_unfinished_mutation_recovery_query_recovers_expired_lease(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Expired Recovery User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=app_user.id,
                max_attempts=2,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            running = queue.claim_next()
            assert running is not None
            with users.database.connect() as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET lease_expires_at = '2000-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (queued.id,),
                )

            unfinished = queue.has_unfinished_mutation_recovery(app_user.id)
            recovered = {job.id: job for job in queue.list_jobs()}[queued.id]

        self.assertTrue(unfinished)
        self.assertEqual(recovered.status, "pending")
        self.assertEqual(recovered.error_text, LEASE_EXPIRED_ERROR)

    def test_unfinished_mutation_recovery_query_releases_terminal_expired_job(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Terminal Recovery User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=app_user.id,
                max_attempts=1,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            running = queue.claim_next()
            assert running is not None
            with users.database.connect() as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET lease_expires_at = '2000-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (queued.id,),
                )

            unfinished = queue.has_unfinished_mutation_recovery(app_user.id)
            recovered = {job.id: job for job in queue.list_jobs()}[queued.id]

        self.assertFalse(unfinished)
        self.assertEqual(recovered.status, "failed")
        self.assertEqual(recovered.error_text, LEASE_EXPIRED_ERROR)

    def test_enqueue_behind_running_job_creates_one_safe_pending_followup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Followup Queue User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            first = queue.enqueue(app_user_id=app_user.id)
            running = queue.claim_next()
            assert running is not None

            followup = queue.enqueue(app_user_id=app_user.id)
            duplicate = queue.enqueue(app_user_id=app_user.id)
            blocked = queue.claim_next()
            queue.complete_success(running, registration_payload_json=None)
            claimed_followup = queue.claim_next()

        self.assertEqual(running.id, first.id)
        self.assertNotEqual(followup.id, running.id)
        self.assertEqual(duplicate.id, followup.id)
        self.assertIsNone(blocked)
        self.assertIsNotNone(claimed_followup)
        self.assertEqual(claimed_followup.id, followup.id)

    def test_running_retry_coalesces_into_fresh_pending_retry_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Fresh Retry Budget")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            older = queue.enqueue(app_user_id=app_user.id, max_attempts=2)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("older-running-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="older_mutation",
                sync_job_id=older.id,
            )
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_mutation_outcomes
                    SET error_code = 'old_code',
                        error_type = 'OldError',
                        error_text = 'old failure'
                    WHERE mutation_id = 'older-running-mutation'
                    """
                )
            running = queue.claim_next()
            self.assertIsNotNone(running)
            followup = queue.enqueue(app_user_id=app_user.id, max_attempts=5)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("fresh-pending-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="fresh_mutation",
                sync_job_id=followup.id,
            )

            authoritative = queue.complete_failure(
                running,
                _failure("temporary older failure", error_code="gateway_busy"),
            )
            jobs = {job.id: job for job in queue.list_jobs()}
            older_outcome = outcomes.outcome_by_id("older-running-mutation")
            fresh_outcome = outcomes.outcome_by_id("fresh-pending-mutation")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(authoritative.id, followup.id)
        self.assertEqual(jobs[older.id].status, "superseded")
        self.assertEqual(jobs[followup.id].status, "pending")
        self.assertEqual(jobs[followup.id].attempts, 0)
        self.assertEqual(jobs[followup.id].max_attempts, 5)
        self.assertIsNotNone(older_outcome)
        self.assertEqual(older_outcome.sync_job_id, followup.id)
        self.assertEqual(older_outcome.error_code, "gateway_busy")
        self.assertEqual(older_outcome.error_type, "TestSyncError")
        self.assertEqual(older_outcome.error_text, "temporary older failure")
        self.assertIsNotNone(fresh_outcome)
        self.assertEqual(fresh_outcome.sync_job_id, followup.id)
        self.assertEqual(fresh_outcome.error_code, "")
        self.assertEqual(fresh_outcome.error_text, "")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_expired_retry_coalesces_into_fresh_pending_retry_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Fresh Lease Budget")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            older = queue.enqueue(app_user_id=app_user.id, max_attempts=1)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("expired-running-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="expired_mutation",
                sync_job_id=older.id,
            )
            running = queue.claim_next()
            self.assertIsNotNone(running)
            followup = queue.enqueue(app_user_id=app_user.id, max_attempts=4)
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET lease_expires_at = '2000-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (running.id,),
                )

            self.assertFalse(queue.has_active_lease(app_user.id))
            jobs = {job.id: job for job in queue.list_jobs()}
            outcome = outcomes.outcome_by_id("expired-running-mutation")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(jobs[older.id].status, "superseded")
        self.assertEqual(jobs[followup.id].status, "pending")
        self.assertEqual(jobs[followup.id].attempts, 0)
        self.assertEqual(jobs[followup.id].max_attempts, 4)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_job_id, followup.id)
        self.assertEqual(outcome.sync_state, "pending")
        self.assertEqual(outcome.error_code, "worker_lease_expired")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_account_success_does_not_hide_active_collection_work(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Aggregate Collection")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            account_job = queue.enqueue(app_user_id=app_user.id)
            queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=60,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed.id, account_job.id)

            queue.complete_success(claimed, registration_payload_json=None)
            account = users.accounts.account_for_user(app_user.id)

        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_media_success_does_not_hide_collection_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Collection Blocker")
            users.accounts.upsert_account(
                replace(
                    _registered_account(app_user.id),
                    sync_status="failed",
                    last_sync_error="collection blocked",
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)

            queue.complete_success(claimed, registration_payload_json=None)
            account = users.accounts.account_for_user(app_user.id)

        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "failed")
        self.assertEqual(account.last_sync_error, "collection blocked")

    def test_terminal_media_failure_has_distinct_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Terminal Media")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=app_user.id,
                max_attempts=1,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("terminal-media-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="media_mutation",
                sync_job_id=queued.id,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)

            failed = queue.complete_failure(
                claimed,
                _failure(
                    "media failed",
                    retryable=False,
                    error_code="media_failed",
                    error_type="MediaSyncError",
                ),
            )
            outcome = outcomes.outcome_by_id("terminal-media-mutation")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(failed.status, "failed")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "media_failed")
        self.assertEqual(outcome.error_code, "media_failed")
        self.assertEqual(outcome.error_type, "MediaSyncError")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "media_failed")

    def test_terminal_mutation_recovery_failure_blocks_account_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Terminal Recovery")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=app_user.id,
                max_attempts=1,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("terminal-recovery-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="terminal_recovery_mutation",
                sync_job_id=queued.id,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)

            failed = queue.complete_failure(
                claimed,
                _failure(
                    "collection recovery failed",
                    retryable=False,
                    error_code="collection_failed",
                    error_type="CollectionSyncError",
                ),
            )
            outcome = outcomes.outcome_by_id("terminal-recovery-mutation")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(failed.status, "failed")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "blocked")
        self.assertEqual(outcome.error_code, "collection_failed")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, "collection recovery failed")

    def test_success_clears_stale_mutation_outcome_error_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Cleared Outcome")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("cleared-outcome-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="cleared_mutation",
                sync_job_id=queued.id,
            )
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_mutation_outcomes
                    SET error_code = 'deadline_exceeded',
                        error_type = 'OldSyncError',
                        error_text = 'old failure'
                    WHERE mutation_id = 'cleared-outcome-mutation'
                    """
                )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)

            queue.complete_success(claimed, registration_payload_json=None)
            outcome = outcomes.outcome_by_id("cleared-outcome-mutation")

        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "synchronized")
        self.assertEqual(outcome.error_code, "")
        self.assertEqual(outcome.error_type, "")
        self.assertEqual(outcome.error_text, "")

    def test_account_to_media_transition_coalesces_existing_pending_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Media Transition User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            existing_media = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            recovery = queue.enqueue(app_user_id=app_user.id)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("older-media-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="older_mutation",
                sync_job_id=existing_media.id,
            )

            transitioned = queue.schedule_pending(
                recovery,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
                delay_seconds=15,
            )
            jobs = {job.id: job for job in queue.list_jobs()}
            outcome = outcomes.outcome_by_id("older-media-mutation")

        self.assertEqual(transitioned.work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertEqual(jobs[existing_media.id].status, "superseded")
        self.assertEqual(jobs[recovery.id].status, "pending")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_job_id, recovery.id)
        self.assertEqual(outcome.sync_state, "media_pending")

    def test_duplicate_enqueue_does_not_invalidate_pending_phase_transition(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Duplicate Transition User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            pending = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=60,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("duplicate-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="duplicate_operation",
                sync_job_id=pending.id,
            )
            duplicate = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=0,
            )
            scheduled = queue.schedule_pending(
                pending,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
                delay_seconds=15,
            )
            outcome = outcomes.outcome_by_id("duplicate-mutation")

        self.assertEqual(duplicate.id, pending.id)
        self.assertEqual(duplicate.not_before_at, "")
        self.assertEqual(scheduled.id, pending.id)
        self.assertEqual(scheduled.status, "pending")
        self.assertEqual(scheduled.work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "media_pending")
        self.assertEqual(outcome.sync_job_id, pending.id)

    def test_claim_during_foreground_sync_gets_distinct_media_followup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Claim Race User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            running = queue.claim_next()
            assert running is not None

            followup = queue.schedule_pending(
                recovery,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
                delay_seconds=15,
            )
            jobs = {job.id: job for job in queue.list_jobs()}

        self.assertEqual(running.id, recovery.id)
        self.assertEqual(jobs[running.id].status, "running")
        self.assertNotEqual(followup.id, running.id)
        self.assertEqual(followup.status, "pending")
        self.assertEqual(followup.work_kind, AnkiUserSyncWorkKind.MEDIA)

    def test_enqueue_never_postpones_existing_pending_work(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Scheduling User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            initial = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=30,
            )
            later_request = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=90,
            )
            immediate = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=0,
            )
            delayed_after_immediate = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=90,
            )

        self.assertEqual(later_request.id, initial.id)
        self.assertEqual(later_request.not_before_at, initial.not_before_at)
        self.assertEqual(immediate.not_before_at, "")
        self.assertEqual(delayed_after_immediate.not_before_at, "")

    def test_cancel_reports_running_race_without_failing_claimed_job(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Cancellation Race User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            running = queue.claim_next()
            assert running is not None

            cancellation = queue.cancel_pending(recovery, error="blocked")
            persisted = {job.id: job for job in queue.list_jobs()}[running.id]
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(cancellation.state, PendingCancellationState.RUNNING)
        self.assertIsNotNone(cancellation.authoritative_job)
        self.assertEqual(cancellation.authoritative_job.id, running.id)
        self.assertEqual(cancellation.terminal_error, "")
        self.assertEqual(persisted.status, "running")
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_cancel_pending_projects_foreground_blocker_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Blocked Projection User")
            users.accounts.upsert_account(
                replace(
                    _registered_account(app_user.id),
                    sync_status="succeeded",
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            recovery = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )

            cancellation = queue.cancel_pending(
                recovery,
                error="full sync required",
            )
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(cancellation.state, PendingCancellationState.APPLIED)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, "full sync required")

    def test_due_time_order_prevents_old_deferred_media_from_starving_account(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            media_user = users.identities.create_user("Deferred Media")
            account_user = users.identities.create_user("New Account")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            media = queue.enqueue(
                app_user_id=media_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            account = queue.enqueue(app_user_id=account_user.id)
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET created_at = '2000-01-01T00:00:00+00:00',
                        not_before_at = '2020-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (media.id,),
                )
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET created_at = '2010-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (account.id,),
                )

            claimed = queue.claim_next()

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.id, account.id)

    def test_deferred_media_slice_does_not_consume_failure_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Deferred Media User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=app_user.id,
                max_attempts=1,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )

            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            deferred = queue.defer(
                claimed,
                delay_seconds=30,
                registration_payload_json='{"hostNum":2,"syncKey":"after"}',
            )
            unavailable = queue.claim_next()
            account = users.accounts.account_for_user(app_user.id)
            _make_job_due(users.database.path, deferred.id)
            resumed = queue.claim_next()

        self.assertEqual(deferred.status, "pending")
        self.assertEqual(deferred.attempts, 0)
        self.assertTrue(deferred.not_before_at)
        self.assertEqual(account.sync_status, "media_pending")
        self.assertEqual(
            account.registration_payload,
            {"hostNum": 2, "syncKey": "after"},
        )
        self.assertIsNone(unavailable)
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed.attempts, 1)
        self.assertEqual(resumed.work_kind, AnkiUserSyncWorkKind.MEDIA)

    def test_deferred_media_does_not_hide_active_collection_work(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Media And Collection")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            media = queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            queue.enqueue(
                app_user_id=app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=60,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed.id, media.id)

            queue.defer(
                claimed,
                delay_seconds=30,
                registration_payload_json=None,
            )
            account = users.accounts.account_for_user(app_user.id)

        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "pending")

    def test_queue_reclaims_expired_job_and_rejects_stale_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Lease User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, max_attempts=2)
            first_claim = queue.claim_next()
            self.assertIsNotNone(first_claim)
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET lease_expires_at = '2000-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (first_claim.id,),
                )

            second_claim = queue.claim_next()
            self.assertIsNone(second_claim)
            recovered = queue.list_jobs()[0]
            _make_job_due(users.database.path, recovered.id)
            second_claim = queue.claim_next()
            self.assertIsNotNone(second_claim)
            with self.assertRaises(AnkiUserSyncLeaseLostError):
                queue.renew_lease(first_claim)
            with self.assertRaises(AnkiUserSyncLeaseLostError):
                queue.complete_success(
                    first_claim,
                    registration_payload_json=None,
                )
            completed = queue.complete_success(
                second_claim,
                registration_payload_json=None,
            )

        self.assertEqual(second_claim.id, first_claim.id)
        self.assertEqual(second_claim.attempts, 2)
        self.assertNotEqual(second_claim.lease_token, first_claim.lease_token)
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(completed.lease_token, "")
        self.assertEqual(completed.lease_expires_at, "")

    def test_queue_fails_expired_job_after_last_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Final Lease User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(app_user_id=app_user.id, max_attempts=1)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("expired-mutation"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=app_user.id,
                operation_name="expired_operation",
                sync_job_id=queued.id,
            )
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET lease_expires_at = '2000-01-01T00:00:00+00:00'
                    WHERE id = ?
                    """,
                    (claimed.id,),
                )

            next_claim = queue.claim_next()
            failed = queue.list_jobs()[0]
            outcome = outcomes.outcome_by_id("expired-mutation")
            account = users.accounts.account_for_user(app_user.id)

        self.assertIsNone(next_claim)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error_text, LEASE_EXPIRED_ERROR)
        self.assertTrue(failed.finished_at)
        self.assertEqual(failed.lease_token, "")
        self.assertEqual(failed.lease_expires_at, "")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "blocked")
        self.assertEqual(outcome.error_code, "worker_lease_expired")
        self.assertEqual(outcome.error_text, LEASE_EXPIRED_ERROR)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, LEASE_EXPIRED_ERROR)

    def test_queue_claim_is_atomic_across_workers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Concurrent Lease User")
            SqliteAnkiUserSyncQueueRepository(users.database).enqueue(app_user_id=app_user.id)

            def claim() -> object:
                worker_users = canonical_user_adapters(users.database.path)
                return SqliteAnkiUserSyncQueueRepository(
                    worker_users.database
                ).claim_next()

            with ThreadPoolExecutor(max_workers=2) as executor:
                claims = list(executor.map(lambda _index: claim(), range(2)))

        claimed = [job for job in claims if job is not None]
        self.assertEqual(len(claimed), 1)

    def test_queue_completion_rolls_back_when_account_projection_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Atomic Completion User")
            users.accounts.upsert_account(_registered_account(app_user.id))
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, max_attempts=1)
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)
            with sqlite3.connect(users.database.path) as connection:
                connection.execute(
                    """
                    CREATE TRIGGER reject_sync_projection
                    BEFORE UPDATE OF sync_status ON anki_accounts
                    BEGIN
                        SELECT RAISE(ABORT, 'projection rejected');
                    END
                    """
                )

            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "projection rejected",
            ):
                queue.complete_failure(claimed, _failure("sync failed"))
            persisted = queue.list_jobs()[0]
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(persisted.status, "running")
        self.assertEqual(persisted.lease_token, claimed.lease_token)
        self.assertEqual(account.sync_status, "pending")

    def test_success_completion_requires_account_and_preserves_claim_on_failure(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Missing Account User")
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, max_attempts=1)
            claimed = queue.claim_next()
            self.assertIsNotNone(claimed)

            with self.assertRaisesRegex(
                LookupError,
                "registered Anki account not found",
            ):
                queue.complete_success(
                    claimed,
                    registration_payload_json='{"syncKey":"after"}',
                )
            persisted = queue.list_jobs()[0]

        self.assertEqual(persisted.status, "running")
        self.assertEqual(persisted.lease_token, claimed.lease_token)

    def test_successful_initial_sync_promotes_syncing_registration_atomically(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(
                Path(temp_dir) / "profiles.sqlite3"
            )
            app_user = users.identities.create_user("Onboarding User")
            users.accounts.upsert_account(
                replace(
                    _registered_account(app_user.id),
                    registration_status="syncing",
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=app_user.id,
                profile_count=1,
                max_attempts=2,
            )
            first = queue.claim_next()
            self.assertIsNotNone(first)
            retry = queue.complete_failure(first, _failure("temporary"))
            account_after_failure = users.accounts.account_for_user(app_user.id)
            _make_job_due(users.database.path, retry.id)
            second = queue.claim_next()
            self.assertIsNotNone(second)
            completed = queue.complete_success(
                second,
                registration_payload_json='{"syncKey":"after"}',
            )
            account_after_success = users.accounts.account_for_user(app_user.id)

        self.assertEqual(retry.status, "pending")
        self.assertEqual(
            account_after_failure.registration_status,
            "syncing",
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(
            account_after_success.registration_status,
            "registered",
        )

    def test_worker_uses_persisted_account_profile_without_discord_identity(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            app_user = users.identities.create_user("Identity Missing")
            users.accounts.upsert_account(_registered_account(app_user.id))
            users.targets.upsert_target(
                StudyTarget(
                    target_id="persisted-profile",
                    app_user_id=app_user.id,
                    anki_account_id=f"user-{app_user.id}",
                    display_name="Persisted Chinese",
                    source_language="en",
                    target_language="zh",
                    language_pack_id="chinese",
                    card_template_id="chinese-vocab-v1",
                    deck_name="Chinese",
                    lookup_deck_name="Chinese",
                    model_name="Chinese JSON Vocab+++",
                    enabled=True,
                    default_for_language=True,
                    guild_id=None,
                    channel_id=None,
                    created_at="",
                    updated_at="",
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user.id, max_attempts=1)
            gateway = _Gateway(RecordingClient)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=gateway,
            )

            processed = worker.run_once()
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(processed[0].status, "succeeded")
        self.assertEqual(account.sync_status, "succeeded")
        self.assertEqual(
            gateway.contexts[0].profile_name,
            f"AnkiBuilderUser-{app_user.id}",
        )

    def test_worker_rechecks_armed_mutation_after_claim_before_sync(self) -> None:
        RecordingClient.calls = []
        RecordingClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-zh", 123, language_pack_id="chinese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Armed Mutation User",
                sync_state={"syncKey": "before"},
            )
            app_user_id = _app_user_id(users, 123)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user_id, max_attempts=1)
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)

            def arm_after_claim() -> None:
                outcomes.arm(
                    armed_mutation(
                        MutationIdentity("interrupted-after-claim"),
                        pre_sync=_ready_preflight(),
                    ),
                    app_user_id=app_user_id,
                    operation_name="add_card",
                )

            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(RecordingClient, on_open=arm_after_claim),
            )

            processed = worker.run_once()
            account = users.accounts.account_for_user(app_user_id)

        self.assertEqual(processed[0].status, "failed")
        self.assertNotIn(
            "sync_collection",
            [action for action, _params in RecordingClient.calls],
        )
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertIn("interrupted Anki mutation", account.last_sync_error)

    def test_worker_applies_state_loads_syncs_profiles_exports_and_unloads(
        self,
    ) -> None:
        RecordingClient.calls = []
        RecordingClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            profiles.upsert_profile(
                _profile("user-zh", 123, language_pack_id="chinese")
            )
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Sync User",
                sync_state={"syncKey": "before"},
            )
            queue.enqueue(app_user_id=_app_user_id(users, 123), profile_count=2)
            gateway = _Gateway(RecordingClient)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {
                                "chinese-vocab-v1": ChineseVocabTemplate(),
                                "japanese-vocab-v1": JapaneseVocabTemplate(),
                            }
                        )
                    )
                ),
                gateway=gateway,
            )

            processed = worker.run_once()
            account = _account_for_discord(users, 123)

        self.assertEqual(processed[0].status, "succeeded")
        self.assertEqual(account.sync_status, "succeeded")
        self.assertEqual(account.registration_payload, {"syncKey": "after"})
        self.assertEqual(len(gateway.contexts), 1)
        self.assertEqual(gateway.contexts[0].priority, AnkiOperationPriority.BACKGROUND)
        self.assertEqual(gateway.contexts[0].runtime_id, "primary")
        self.assertEqual(gateway.contexts[0].profile_name, "AnkiBuilderUser-123")
        self.assertEqual(
            gateway.contexts[0].profile_sync_state,
            {"syncKey": "before"},
        )
        actions = [action for action, _params in RecordingClient.calls]
        self.assertEqual(
            actions[0:3],
            [
                "ankiBuilderLoadUserProfile",
                "version",
                "sync_collection",
            ],
        )
        self.assertNotIn("full_download", actions)
        self.assertIn(
            ("sync_collection", {"include_media": False}),
            RecordingClient.calls,
        )
        self.assertEqual(
            actions[-2:], ["ankiBuilderExportSyncState", "ankiBuilderUnloadToIdle"]
        )
        timeouts = dict(RecordingClient.timeouts)
        self.assertEqual(timeouts["sync_media"], MEDIA_SYNC_SLICE_SECONDS)

    def test_worker_full_downloads_empty_profile_when_required(self) -> None:
        FullSyncRequiredEmptyClient.calls = []
        FullSyncRequiredEmptyClient.timeouts = []
        FullSyncRequiredEmptyClient.sync_calls = 0
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Sync User",
                sync_state={"syncKey": "before"},
            )
            initial = _account_for_discord(users, 123)
            users.accounts.upsert_account(replace(
                initial, registration_status="syncing",
                anki_profile_name=f"AnkiBuilderAccount-{initial.app_user_id}-" + "a" * 32,
                registration_payload_json='{"syncKey":"before","ankiBuilderAccountBindingVersion":1}',
            ))
            queue.enqueue(app_user_id=_app_user_id(users, 123), profile_count=1)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {
                                "chinese-vocab-v1": ChineseVocabTemplate(),
                                "japanese-vocab-v1": JapaneseVocabTemplate(),
                            }
                        )
                    )
                ),
                gateway=_Gateway(FullSyncRequiredEmptyClient),
            )

            processed = worker.run_once()

        self.assertEqual(processed[0].status, "succeeded")
        actions = [action for action, _params in FullSyncRequiredEmptyClient.calls]
        self.assertIn("findNotes", actions)
        self.assertIn("full_download", actions)
        self.assertEqual(
            actions[-2:], ["ankiBuilderExportSyncState", "ankiBuilderUnloadToIdle"]
        )
        timeouts = dict(FullSyncRequiredEmptyClient.timeouts)
        self.assertEqual(
            timeouts["full_download"], SYNC_ACTION_TIMEOUT_SECONDS
        )

    def test_mutation_recovery_never_full_downloads_empty_profile(self) -> None:
        FullSyncRequiredEmptyClient.calls = []
        FullSyncRequiredEmptyClient.timeouts = []
        FullSyncRequiredEmptyClient.sync_calls = 0
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Mutation Recovery User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=_app_user_id(users, 123),
                max_attempts=3,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"japanese-vocab-v1": JapaneseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(FullSyncRequiredEmptyClient),
            )

            processed = worker.run_once()
            account = _account_for_discord(users, 123)

        self.assertEqual(processed[0].status, "failed")
        self.assertEqual(processed[0].attempts, 1)
        self.assertNotIn(
            "findNotes",
            [action for action, _params in FullSyncRequiredEmptyClient.calls],
        )
        self.assertNotIn(
            "full_download",
            [action for action, _params in FullSyncRequiredEmptyClient.calls],
        )
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertIn("AnkiWeb requires a full collection sync", account.last_sync_error)
        self.assertNotIn("DESCRIPTOR", account.last_sync_error)

    def test_conditioned_mutation_recovery_verifies_after_sync_and_succeeds(
        self,
    ) -> None:
        ConditionedRecoveryClient.reset()
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profile = _profile("user-zh", 123, language_pack_id="chinese")
            profiles.upsert_profile(profile)
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Conditioned Recovery User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=account.app_user_id,
                max_attempts=3,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("conditioned-recovery-success"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=account.app_user_id,
                operation_name="recreate_card",
                sync_job_id=queued.id,
                postcondition=_card_postcondition(profile),
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(ConditionedRecoveryClient),
            )

            processed = worker.run_once()
            outcome = outcomes.outcome_by_id("conditioned-recovery-success")
            projected = users.accounts.account_for_user(account.app_user_id)
            unresolved = outcomes.has_unresolved_for_user(account.app_user_id)

        self.assertEqual(processed[0].status, "succeeded")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "synchronized")
        self.assertFalse(unresolved)
        self.assertIsNotNone(projected)
        self.assertEqual(projected.registration_payload, {"syncKey": "after"})
        actions = [action for action, _params in ConditionedRecoveryClient.calls]
        self.assertLess(
            actions.index("ankiBuilderExportSyncState"),
            actions.index("notesInfo"),
        )
        self.assertLess(actions.index("notesInfo"), actions.index("cardsInfo"))
        self.assertLess(
            actions.index("cardsInfo"),
            actions.index("ankiBuilderUnloadToIdle"),
        )

    def test_conditioned_recovery_missing_card_is_terminal_and_unfenced(
        self,
    ) -> None:
        ConditionedRecoveryClient.reset(card_ids=())
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profile = _profile("user-zh", 123, language_pack_id="chinese")
            profiles.upsert_profile(profile)
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Missing Card Recovery User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=account.app_user_id,
                max_attempts=3,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("conditioned-recovery-conflict"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=account.app_user_id,
                operation_name="recreate_card",
                sync_job_id=queued.id,
                postcondition=_card_postcondition(profile),
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(ConditionedRecoveryClient),
            )

            processed = worker.run_once()
            outcome = outcomes.outcome_by_id("conditioned-recovery-conflict")
            unresolved = outcomes.has_unresolved_for_user(account.app_user_id)
            unfinished = queue.has_unfinished_mutation_recovery(
                account.app_user_id
            )
            worker_fence = queue.has_unresolved_mutation_intent(
                account.app_user_id
            )
            projected_account = users.accounts.account_for_user(
                account.app_user_id
            )

        self.assertEqual(processed[0].status, "failed")
        self.assertEqual(processed[0].attempts, 1)
        self.assertIn("no generated cards", processed[0].error_text)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "remote_state_conflict")
        self.assertEqual(outcome.error_code, "remote_state_conflict")
        self.assertFalse(unresolved)
        self.assertFalse(unfinished)
        self.assertFalse(worker_fence)
        self.assertIsNotNone(projected_account)
        self.assertEqual(projected_account.sync_status, "failed")
        self.assertIn("no generated cards", projected_account.last_sync_error)
        self.assertNotIn(
            "cardsInfo",
            [action for action, _params in ConditionedRecoveryClient.calls],
        )

    def test_conditioned_recovery_retries_transient_verifier_with_exported_state(
        self,
    ) -> None:
        ConditionedRecoveryClient.reset(transient_read_failures=1)
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            profile = _profile("user-zh", 123, language_pack_id="chinese")
            profiles.upsert_profile(profile)
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Transient Verification User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=account.app_user_id,
                max_attempts=3,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("conditioned-recovery-retry"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=account.app_user_id,
                operation_name="recreate_card",
                sync_job_id=queued.id,
                postcondition=_card_postcondition(profile),
            )
            gateway = _Gateway(ConditionedRecoveryClient)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=gateway,
            )

            first = worker.run_once()[0]
            after_first = users.accounts.account_for_user(account.app_user_id)
            first_outcome = outcomes.outcome_by_id(
                "conditioned-recovery-retry"
            )
            _make_job_due(path, queued.id)
            second = worker.run_once()[0]
            final_outcome = outcomes.outcome_by_id(
                "conditioned-recovery-retry"
            )

        self.assertEqual(first.status, "pending")
        self.assertEqual(first.attempts, 1)
        self.assertIsNotNone(after_first)
        self.assertEqual(after_first.registration_payload, {"syncKey": "after"})
        self.assertIsNotNone(first_outcome)
        self.assertEqual(first_outcome.sync_state, "pending")
        self.assertEqual(
            first_outcome.error_code,
            "postcondition_read_unavailable",
        )
        self.assertEqual(second.status, "succeeded")
        self.assertEqual(second.attempts, 2)
        self.assertIsNotNone(final_outcome)
        self.assertEqual(final_outcome.sync_state, "synchronized")
        self.assertEqual(gateway.contexts[0].profile_sync_state, {"syncKey": "before"})
        self.assertEqual(gateway.contexts[1].profile_sync_state, {"syncKey": "after"})
        self.assertEqual(ConditionedRecoveryClient.postcondition_reads, 2)

    def test_legacy_recovery_without_postcondition_keeps_prior_behavior(self) -> None:
        RecordingClient.calls = []
        RecordingClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-zh", 123, language_pack_id="chinese")
            )
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Legacy Recovery User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queued = queue.enqueue(
                app_user_id=account.app_user_id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            outcomes = SqliteCommittedMutationOutcomeStore(users.database)
            outcomes.record(
                pending_mutation(
                    MutationIdentity("legacy-empty-condition"),
                    pre_sync=_ready_preflight(),
                ),
                app_user_id=account.app_user_id,
                operation_name="legacy_mutation",
                sync_job_id=queued.id,
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(RecordingClient),
            )

            processed = worker.run_once()
            outcome = outcomes.outcome_by_id("legacy-empty-condition")

        self.assertEqual(processed[0].status, "succeeded")
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome.sync_state, "synchronized")
        self.assertEqual(outcome.postcondition_json, "")
        actions = [action for action, _params in RecordingClient.calls]
        self.assertNotIn("notesInfo", actions)
        self.assertNotIn("cardsInfo", actions)

    def test_account_job_defers_without_sync_while_mutation_recovery_is_pending(
        self,
    ) -> None:
        RecordingClient.calls = []
        RecordingClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Deferred Account User",
                sync_state={"syncKey": "before"},
            )
            app_user_id = _app_user_id(users, 123)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            account_job = queue.enqueue(app_user_id=app_user_id)
            recovery_job = queue.enqueue(
                app_user_id=app_user_id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                delay_seconds=60,
            )
            account_before = users.accounts.upsert_account(
                replace(
                    users.accounts.account_for_user(app_user_id),
                    registration_status="syncing",
                    last_sync_at="2000-01-01T00:00:00+00:00",
                )
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"japanese-vocab-v1": JapaneseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(RecordingClient),
            )

            processed = worker.run_once()
            jobs = {item.id: item for item in queue.list_jobs()}
            account_after = users.accounts.account_for_user(app_user_id)

        self.assertEqual(processed[0].id, account_job.id)
        self.assertEqual(processed[0].status, "pending")
        self.assertEqual(processed[0].attempts, 0)
        self.assertTrue(processed[0].not_before_at)
        self.assertEqual(jobs[recovery_job.id].status, "pending")
        self.assertEqual(account_after.registration_status, "syncing")
        self.assertEqual(account_after.last_sync_at, account_before.last_sync_at)
        self.assertEqual(
            account_after.registration_payload_json,
            account_before.registration_payload_json,
        )
        self.assertEqual(account_after.sync_status, "pending")
        self.assertNotIn(
            "sync_collection",
            [action for action, _params in RecordingClient.calls],
        )
        self.assertNotIn(
            "full_download",
            [action for action, _params in RecordingClient.calls],
        )

    def test_worker_refuses_full_download_when_local_profile_has_notes(self) -> None:
        FullSyncRequiredNonEmptyClient.calls = []
        FullSyncRequiredNonEmptyClient.timeouts = []
        FullSyncRequiredNonEmptyClient.sync_calls = 0
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Sync User",
                sync_state={"syncKey": "before"},
            )
            queue.enqueue(
                app_user_id=_app_user_id(users, 123),
                profile_count=1,
                max_attempts=3,
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {
                                "chinese-vocab-v1": ChineseVocabTemplate(),
                                "japanese-vocab-v1": JapaneseVocabTemplate(),
                            }
                        )
                    )
                ),
                gateway=_Gateway(FullSyncRequiredNonEmptyClient),
            )

            processed = worker.run_once()
            account = _account_for_discord(users, 123)

        self.assertEqual(processed[0].status, "failed")
        self.assertEqual(processed[0].attempts, 1)
        self.assertIsNotNone(account)
        self.assertEqual(account.sync_status, "blocked")
        self.assertIn(
            "No full upload or automatic replacement", account.last_sync_error
        )
        actions = [action for action, _params in FullSyncRequiredNonEmptyClient.calls]
        self.assertNotIn("findNotes", actions)
        self.assertNotIn("full_download", actions)
        self.assertEqual(actions[-1], "ankiBuilderUnloadToIdle")

    def test_worker_converts_unfinished_account_media_to_resumable_media_work(
        self,
    ) -> None:
        MediaDeferringClient.calls = []
        MediaDeferringClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-zh", 123, language_pack_id="chinese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Media User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=_app_user_id(users, 123), max_attempts=1)
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(MediaDeferringClient),
            )

            processed = worker.run_once()
            unavailable = queue.claim_next()
            account = _account_for_discord(users, 123)

        self.assertEqual(processed[0].status, "pending")
        self.assertEqual(processed[0].attempts, 0)
        self.assertEqual(processed[0].work_kind, AnkiUserSyncWorkKind.MEDIA)
        self.assertTrue(processed[0].not_before_at)
        self.assertIsNone(unavailable)
        self.assertEqual(account.registration_payload, {"syncKey": "after"})
        self.assertEqual(account.sync_status, "media_pending")

    def test_worker_resumes_media_without_repeating_collection_provisioning(
        self,
    ) -> None:
        RecordingClient.calls = []
        RecordingClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            users = self.database_template.copy(Path(temp_dir) / "profiles.sqlite3")
            profiles = users.profile_repository()
            profiles.upsert_profile(
                _profile("user-zh", 123, language_pack_id="chinese")
            )
            account = _register_account(
                users,
                discord_user_id=123,
                display_label="Media Resume User",
                sync_state={"syncKey": "before"},
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(
                app_user_id=account.app_user_id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {"chinese-vocab-v1": ChineseVocabTemplate()}
                        )
                    )
                ),
                gateway=_Gateway(RecordingClient),
            )

            processed = worker.run_once()

        self.assertEqual(processed[0].status, "succeeded")
        sync_calls = [
            params
            for action, params in RecordingClient.calls
            if action == "sync_collection"
        ]
        self.assertEqual(sync_calls, [])
        self.assertIn(("sync_media", {}), RecordingClient.calls)

    def test_worker_unloads_even_when_profile_validation_fails(self) -> None:
        FailingModelClient.calls = []
        FailingModelClient.timeouts = []
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = self.database_template.copy(path)
            profiles = users.profile_repository()
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            profiles.upsert_profile(
                _profile("user-ja", 123, language_pack_id="japanese")
            )
            _register_account(
                users,
                discord_user_id=123,
                display_label="Sync User",
                sync_state={"syncKey": "before"},
            )
            queue.enqueue(
                app_user_id=_app_user_id(users, 123),
                profile_count=1,
                max_attempts=1,
            )
            worker = AnkiUserSyncWorkerService(
                identities=users.identities,
                accounts=users.accounts,
                profiles=profiles,
                queue=queue,
                account_sync=AnkiAccountSyncService(
                    _provisioner(
                        CardTemplateRegistry(
                            {
                                "chinese-vocab-v1": ChineseVocabTemplate(),
                                "japanese-vocab-v1": JapaneseVocabTemplate(),
                            }
                        )
                    )
                ),
                gateway=_Gateway(FailingModelClient),
            )

            processed = worker.run_once()

        self.assertEqual(processed[0].status, "failed")
        self.assertEqual(FailingModelClient.calls[-1][0], "ankiBuilderUnloadToIdle")


def _register_account(
    users: CanonicalUserAdapters,
    *,
    discord_user_id: int,
    display_label: str,
    sync_state: object,
    status: str = "active",
) -> AnkiAccount:
    app_user = users.identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        display_label,
    )
    existing = users.accounts.account_for_user(app_user.id)
    return users.accounts.upsert_account(
        AnkiAccount(
            account_id=existing.account_id if existing else f"user-{app_user.id}",
            app_user_id=app_user.id,
            display_label=display_label,
            anki_runtime_id="primary",
            anki_profile_name=f"AnkiBuilderUser-{int(discord_user_id)}",
            registration_status="registered" if status == "active" else "disabled",
            sync_status=existing.sync_status if existing else "idle",
            last_sync_at=existing.last_sync_at if existing else "",
            last_sync_error=existing.last_sync_error if existing else "",
            registration_payload_json=json.dumps(sync_state, sort_keys=True),
            created_at=existing.created_at if existing else "",
            updated_at=existing.updated_at if existing else "",
        )
    )


def _registered_account(app_user_id: int) -> AnkiAccount:
    return AnkiAccount(
        account_id=f"user-{app_user_id}",
        app_user_id=app_user_id,
        display_label="Registered User",
        anki_runtime_id="primary",
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json='{"syncKey":"persisted-key"}',
        created_at="",
        updated_at="",
    )


def _app_user_id(
    users: CanonicalUserAdapters,
    discord_user_id: int,
) -> int:
    user = users.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, str(int(discord_user_id)))
    if user is None:
        raise AssertionError(f"missing app user for Discord id {discord_user_id}")
    return user.id


def _account_for_discord(
    users: CanonicalUserAdapters,
    discord_user_id: int,
) -> AnkiAccount | None:
    user = users.identities.user_for_identity(DISCORD_IDENTITY_PROVIDER, str(int(discord_user_id)))
    return users.accounts.account_for_user(user.id) if user is not None else None


def _provisioner(
    card_templates: CardTemplateRegistry,
) -> StudyTargetProvisioner:
    return StudyTargetProvisioner(
        card_templates=card_templates,
        note_types=default_anki_note_type_registry(),
    )


class RecordingClient(FakeAnkiConnectClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []

    def invoke(
        self,
        action: str,
        params: dict | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ):
        payload = params or {}
        timeout = 60 if timeout_seconds is None else timeout_seconds
        self.__class__.calls.append((action, payload))
        self.__class__.timeouts.append((action, timeout))
        if action == "ankiBuilderExportSyncState":
            return {"syncKey": "after"}
        return super().invoke(
            action,
            params,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        self.__class__.calls.append(
            ("sync_collection", {"include_media": include_media})
        )
        self.__class__.timeouts.append(("sync_collection", timeout_seconds))

    def sync_media(self, *, timeout_seconds: float) -> None:
        self.__class__.calls.append(("sync_media", {}))
        self.__class__.timeouts.append(("sync_media", timeout_seconds))

    def download_full_sync(self, *, timeout_seconds: float) -> None:
        self.__class__.calls.append(("full_download", {}))
        self.__class__.timeouts.append(("full_download", timeout_seconds))


class _TransientPostconditionReadError(RuntimeError):
    code = "postcondition_read_unavailable"
    retryable = True


class ConditionedRecoveryClient(RecordingClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []
    configured_card_ids: tuple[int, ...] = (10_101,)
    transient_read_failures = 0
    postcondition_reads = 0

    @classmethod
    def reset(
        cls,
        *,
        card_ids: tuple[int, ...] = (10_101,),
        transient_read_failures: int = 0,
    ) -> None:
        cls.calls = []
        cls.timeouts = []
        cls.configured_card_ids = card_ids
        cls.transient_read_failures = transient_read_failures
        cls.postcondition_reads = 0

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields_by_note[101] = {
            "NoteKey": "note-key-1",
            "Definition": "definition",
        }
        self.model_by_note[101] = "Chinese JSON Vocab+++"
        self.cards_by_note[101] = list(self.__class__.configured_card_ids)
        self.deck_by_card.update(
            {
                card_id: "Chinese"
                for card_id in self.__class__.configured_card_ids
            }
        )

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.__class__.postcondition_reads += 1
        if self.__class__.transient_read_failures:
            self.__class__.transient_read_failures -= 1
            raise _TransientPostconditionReadError(
                "postcondition note read is temporarily unavailable"
            )
        return super().notes_info(note_ids)


class FullSyncRequiredEmptyClient(RecordingClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []
    sync_calls = 0

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        self.__class__.calls.append(
            ("sync_collection", {"include_media": include_media})
        )
        self.__class__.timeouts.append(("sync_collection", timeout_seconds))
        if not include_media:
            self.__class__.sync_calls += 1
            if self.__class__.sync_calls == 1:
                raise AnkiSyncError(
                    job_id="job",
                    mode=AnkiSyncMode.COLLECTION,
                    code=AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
                    message="full sync required",
                    retryable=False,
                )


class MediaDeferringClient(RecordingClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []

    def sync_media(self, *, timeout_seconds: float) -> None:
        super().sync_media(timeout_seconds=timeout_seconds)
        raise AnkiSyncError(
            job_id="media-job", mode=AnkiSyncMode.MEDIA,
            code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
            message="media slice elapsed", retryable=True,
        )


class FullSyncRequiredNonEmptyClient(FullSyncRequiredEmptyClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []
    sync_calls = 0

    def invoke(
        self,
        action: str,
        params: dict | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ):
        payload = params or {}
        timeout = 60 if timeout_seconds is None else timeout_seconds
        if action == "findNotes":
            self.__class__.calls.append((action, payload))
            self.__class__.timeouts.append((action, timeout))
            return [101]
        return super().invoke(
            action,
            params,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )


class FailingModelClient(RecordingClient):
    calls: list[tuple[str, dict]] = []
    timeouts: list[tuple[str, float]] = []

    def invoke(
        self,
        action: str,
        params: dict | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ):
        payload = params or {}
        timeout = 60 if timeout_seconds is None else timeout_seconds
        self.__class__.calls.append((action, payload))
        self.__class__.timeouts.append((action, timeout))
        if action == "modelNames":
            return ["Japanese JSON Vocab"]
        if action == "modelFieldNames":
            return ["Expression"]
        if action == "ankiBuilderExportSyncState":
            return {"syncKey": "after"}
        return FakeAnkiConnectClient.invoke(
            self,
            action,
            params,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )


class _Gateway:
    def __init__(self, client_type, *, on_open=None) -> None:
        self.client_type = client_type
        self.on_open = on_open
        self.contexts = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        if context.profile_name is None:
            raise AssertionError("sync sessions require a physical profile")
        client = self.client_type(
            profiles=("AnkiBuilderIdle", context.profile_name),
        )
        client.invoke(
            "ankiBuilderLoadUserProfile",
            {
                "profileName": context.profile_name,
                "syncState": context.profile_sync_state,
            },
        )
        try:
            if self.on_open is not None:
                self.on_open()
            yield client
        finally:
            client.invoke(
                "ankiBuilderUnloadToIdle",
                {"profileName": "AnkiBuilderIdle"},
            )


class _AdmissionBusyGateway(_Gateway):
    def __init__(self, client_type, *, busy_count: int) -> None:
        super().__init__(client_type)
        self.busy_count = busy_count
        self.admission_attempts = 0

    @contextmanager
    def open_session(self, context):
        self.admission_attempts += 1
        if self.admission_attempts <= self.busy_count:
            raise AnkiBusyError("Anki runtime admission is busy")
        with super().open_session(context) as client:
            yield client


class _BusyAccountSync:
    def synchronize(self, *_args, **_kwargs):
        raise AnkiBusyError("Anki operation is busy after admission")


class _ServerDownloadRecoveryQueue:
    def __init__(self, job: AnkiUserSyncQueueJob) -> None:
        self.job = job
        self.claimed = False

    def claim_next(
        self,
        *,
        exclude_job_ids: frozenset[str] = frozenset(),
    ) -> AnkiUserSyncQueueJob | None:
        if self.claimed or self.job.id in exclude_job_ids:
            return None
        self.claimed = True
        return self.job

class _UnexpectedNormalSyncDependency:
    def __getattr__(self, name: str):
        raise AssertionError(
            f"normal sync dependency must not be used for recovery: {name}"
        )


def _claimed_server_download_recovery_job() -> AnkiUserSyncQueueJob:
    return AnkiUserSyncQueueJob(
        id="server-download-recovery-job",
        app_user_id=2468,
        status="running",
        attempts=1,
        max_attempts=1,
        error_text="",
        profile_count=1,
        created_at="created",
        updated_at="updated",
        started_at="started",
        lease_token="recovery-lease",
        lease_expires_at="later",
        work_kind=AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY,
    )


def _server_download_recovery_worker(
    job: AnkiUserSyncQueueJob,
) -> tuple[
    AnkiUserSyncWorkerService,
    _ServerDownloadRecoveryQueue,
    _Gateway,
]:
    queue = _ServerDownloadRecoveryQueue(job)
    gateway = _Gateway(RecordingClient)
    unexpected = _UnexpectedNormalSyncDependency()
    return (
        AnkiUserSyncWorkerService(
            identities=unexpected,
            accounts=unexpected,
            profiles=unexpected,
            queue=queue,  # type: ignore[arg-type]
            account_sync=unexpected,  # type: ignore[arg-type]
            gateway=gateway,
        ),
        queue,
        gateway,
    )


def _make_job_due(path: Path, job_id: str) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            UPDATE anki_user_sync_queue
            SET not_before_at = '2000-01-01T00:00:00+00:00'
            WHERE id = ?
            """,
            (job_id,),
        )


def _failure(
    message: str,
    *,
    retryable: bool = True,
    error_code: str = "test_failure",
    error_type: str = "TestSyncError",
) -> AnkiUserSyncFailure:
    return AnkiUserSyncFailure(
        message=message,
        error_code=error_code,
        error_type=error_type,
        retryable=retryable,
    )


def _ready_preflight() -> PreWriteSyncOutcome:
    return PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)


def _card_postcondition(profile: StudyProfile):
    return build_note_cards_postcondition(
        profile,
        note_key_field="NoteKey",
        targets=((101, "note-key-1", True, {"Definition": "definition"}),),
    )


def _profile(
    profile_id: str, owner_user_id: int | None, *, language_pack_id: str
) -> StudyProfile:
    if language_pack_id == "japanese":
        return StudyProfile(
            profile_id=profile_id,
            display_name="Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese",
            model_name="Japanese JSON Vocab",
            source_language="en",
            target_language="ja",
            language_pack_id="japanese",
            card_template_id="japanese-vocab-v1",
            owner_user_id=owner_user_id,
        )
    return StudyProfile(
        profile_id=profile_id,
        display_name="Chinese",
        anki_runtime_id="primary",
        deck_name="Chinese",
        model_name="Chinese JSON Vocab+++",
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        owner_user_id=owner_user_id,
    )


if __name__ == "__main__":
    unittest.main()
