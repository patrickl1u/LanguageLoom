"""Behavior tests for source-preserving dedicated-profile recovery."""

from __future__ import annotations

import base64
import json
import sqlite3
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from anki_builder_app.administration.errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationValidationError,
)
from anki_builder_app.administration.profile_recovery import (
    ProfileRecoveryRequest,
    ProfileRecoveryService,
    ProfileRecoverySourceInventory,
)
from anki_builder_app.administration.profile_recovery_snapshot import (
    SqliteProfileRecoverySnapshotReader,
)
from anki_builder_app.anki_runtime import (
    ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
    AnkiOperationAccessMode,
    AnkiProfileLoadMode,
    AnkiSyncMode,
    AnkiSyncResult,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.repository import (
    CanonicalStudyProfileRepository,
)
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
    AnkiUserSyncWorkKind,
    ServerDownloadRecoveryPhase,
)
from anki_builder_app.user_sync.mutation_outcome_repository import (
    SqliteCommittedMutationOutcomeStore,
)
from anki_builder_app.user_sync.repository import (
    SqliteAnkiUserSyncQueueRepository,
)
from anki_builder_app.user_sync.server_download_recovery_repository import (
    SqliteServerDownloadRecoveryStore,
)
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
    AnkiRuntime,
)
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import (
    SqliteUserIdentityRepository,
)
from anki_builder_app.study_targets.repository import SqliteStudyTargetRepository

_DISCORD_USER_ID = 123_456_789_012_345_678
_DESTINATION_PVC = "fixture-anki-volume"


class ProfileRecoveryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.database = RuntimeDatabase.initialize(
            Path(self.temp_dir.name) / "profiles.sqlite3"
        )
        self.snapshot_path = Path(self.temp_dir.name) / "collection.anki2"
        _discovery_snapshot(self.snapshot_path)
        self.unit_of_work = SqliteCanonicalUnitOfWorkFactory(self.database)
        with self.unit_of_work.open() as users:
            users.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime_id="primary",
                    display_name="Source",
                    anki_connect_url="http://source-anki:8765",
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )
            users.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime_id="recovery-destination",
                    display_name="Dedicated",
                    anki_connect_url="http://destination-anki:8765",
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )
            self.app_user = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(_DISCORD_USER_ID),
                "Recovery User",
            )
            account = users.accounts.upsert_account(_account(self.app_user.id))
            users.targets.upsert_target(_target(account, self.app_user.id))
            users.targets.select_target(self.app_user.id, "default-chinese")

        identities = SqliteUserIdentityRepository(self.database)
        accounts = SqliteAnkiAccountRepository(self.database)
        targets = SqliteStudyTargetRepository(self.database)
        profiles = CanonicalStudyProfileRepository(
            identities,
            accounts,
            targets,
            self.unit_of_work,
        )
        self.state = _AnkiState()
        self.gateway = _Gateway(self.state)
        self.service = ProfileRecoveryService(
            destination_runtime_id="recovery-destination",
            identities=identities,
            accounts=accounts,
            profiles=profiles,
            unit_of_work=self.unit_of_work,
            gateway=self.gateway,
            snapshot_reader=SqliteProfileRecoverySnapshotReader(),
            audit=SqliteAuditEventStore(self.database),
        )

    def test_discover_rejects_a_runtime_other_than_the_configured_destination(self) -> None:
        request = replace(_discover_request(), destination_runtime_id="other-destination")
        with self.assertRaisesRegex(AdministrationValidationError, "configured recovery destination"):
            self.service.inspect(request, snapshot_path=self.snapshot_path)

    def test_discover_is_read_only_and_returns_only_content_free_digests(
        self,
    ) -> None:
        inspection = self.service.inspect(
            _discover_request(),
            snapshot_path=self.snapshot_path,
        )

        self.assertEqual(inspection.local_note_count, 30)
        self.assertEqual(inspection.target_card_count, 17)
        self.assertEqual(len(inspection.inventory_sha256), 64)
        self.assertEqual(len(inspection.authorization_sha256), 64)
        self.assertEqual(self.gateway.contexts, [])
        self.assertEqual(self.state.download_count, 0)
        self.assertEqual(self.state.source_note_ids, tuple(range(1, 31)))

    def test_discover_can_derive_the_changed_local_note_count(self) -> None:
        inspection = self.service.inspect(
            replace(_discover_request(), expected_local_note_count=-1),
            snapshot_path=self.snapshot_path,
        )

        self.assertEqual(inspection.local_note_count, 30)
        with self.assertRaisesRegex(
            AdministrationConflictError,
            "local note count",
        ):
            self.service.inspect(
                replace(_discover_request(), expected_local_note_count=29),
                snapshot_path=self.snapshot_path,
            )

    def test_discover_digest_binds_source_collection_semantics(self) -> None:
        before = self.service.inspect(
            _discover_request(),
            snapshot_path=self.snapshot_path,
        )
        with sqlite3.connect(self.snapshot_path) as connection:
            connection.execute(
                "UPDATE notes SET flds = ? WHERE id = 1",
                ("changed\x1f[sound:voice.mp3]",),
            )

        after = self.service.inspect(
            _discover_request(),
            snapshot_path=self.snapshot_path,
        )

        self.assertNotEqual(after.inventory_sha256, before.inventory_sha256)
        self.assertNotEqual(
            after.authorization_sha256,
            before.authorization_sha256,
        )

    def test_authorize_binds_source_digest_floor_destination_without_gateway(
        self,
    ) -> None:
        request = self._authorized_request()
        gateway_count = len(self.gateway.contexts)

        recovery = self.service.authorize(request)

        self.assertEqual(len(self.gateway.contexts), gateway_count)
        self.assertEqual(recovery.phase, ServerDownloadRecoveryPhase.AUTHORIZED)
        self.assertEqual(recovery.source_runtime_id, "primary")
        self.assertEqual(recovery.destination_runtime_id, "recovery-destination")
        self.assertEqual(recovery.destination_pvc_name, _DESTINATION_PVC)
        self.assertEqual(
            recovery.source_inventory_sha256,
            request.source_inventory_sha256,
        )
        self.assertEqual(recovery.authorization_sha256, request.authorization_sha256)

    def test_durable_resume_revalidates_snapshot_against_owned_maintenance_fence(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        inspection = self.service.revalidate_source_snapshot(
            request,
            snapshot_path=self.snapshot_path,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(
            inspection.inventory_sha256,
            recovery.source_inventory_sha256,
        )
        self.assertEqual(
            inspection.authorization_sha256,
            recovery.authorization_sha256,
        )
        self.assertEqual(self.gateway.contexts, [])

    def test_durable_resume_revalidation_rejects_changed_source_or_fence(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        with sqlite3.connect(self.snapshot_path) as connection:
            connection.execute(
                "UPDATE notes SET flds = ? WHERE id = 1",
                ("changed after suspension\x1f[sound:voice.mp3]",),
            )

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "does not match durable recovery authority",
        ):
            self.service.revalidate_source_snapshot(
                request,
                snapshot_path=self.snapshot_path,
                recovery_job_id=recovery.sync_job_id,
            )

        with sqlite3.connect(self.snapshot_path) as connection:
            connection.execute(
                "UPDATE notes SET flds = ? WHERE id = 1",
                ("word-1\x1f[sound:voice.mp3]",),
            )
        with self.unit_of_work.open() as users:
            account = users.accounts.account_for_user(self.app_user.id)
            assert account is not None
            users.accounts.upsert_account(
                replace(account, sync_status="maintenance:other")
            )
        with self.assertRaisesRegex(
            AdministrationConflictError,
            "maintenance fence changed",
        ):
            self.service.revalidate_source_snapshot(
                request,
                snapshot_path=self.snapshot_path,
                recovery_job_id=recovery.sync_job_id,
            )

    def test_source_inventory_authorization_computes_digest_without_gateway(
        self,
    ) -> None:
        request = _source_inventory_request()
        source = _source_inventory(self.app_user.id)

        recovery = self.service.authorize_source_inventory(
            request,
            source=source,
        )

        self.assertEqual(self.gateway.contexts, [])
        self.assertEqual(recovery.app_user_id, self.app_user.id)
        self.assertEqual(recovery.account_id, source.account_id)
        self.assertEqual(recovery.source_runtime_id, source.runtime_id)
        self.assertEqual(
            recovery.source_inventory_sha256,
            source.inventory_sha256,
        )
        self.assertEqual(len(recovery.authorization_sha256), 64)
        self.assertNotEqual(recovery.authorization_sha256, source.inventory_sha256)

    def test_source_inventory_authorization_rejects_ambiguous_identity(self) -> None:
        request = _source_inventory_request()
        source = _source_inventory(self.app_user.id)
        mismatches = (
            replace(source, discord_user_id=source.discord_user_id + 1),
            replace(source, app_user_id=source.app_user_id + 1),
            replace(source, account_id="another-account"),
            replace(source, runtime_id="another-runtime"),
            replace(source, profile_name="Another Profile"),
            replace(source, target_id="another-target"),
            replace(source, deck_name="Another Deck"),
            replace(source, model_name="Another Model"),
            replace(source, local_note_count=source.local_note_count + 1),
        )

        for mismatch in mismatches:
            with (
                self.subTest(mismatch=mismatch),
                self.assertRaisesRegex(
                    AdministrationConflictError,
                    "canonical account and target",
                ),
            ):
                self.service.authorize_source_inventory(
                    request,
                    source=mismatch,
                )

        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )
        assert account is not None
        self.assertEqual(account.registration_status, "registered")
        self.assertEqual(
            SqliteAnkiUserSyncQueueRepository(self.database).list_jobs(),
            [],
        )
        self.assertEqual(self.gateway.contexts, [])

    def test_source_inventory_authorization_rejects_digest_mismatch_and_replays(
        self,
    ) -> None:
        request = _source_inventory_request()
        source = _source_inventory(self.app_user.id)
        with self.assertRaisesRegex(
            AdministrationValidationError,
            "computes its own digest",
        ):
            self.service.authorize_source_inventory(
                replace(request, authorization_sha256="c" * 64),
                source=source,
            )
        with self.assertRaisesRegex(
            AdministrationConflictError,
            "digest does not match",
        ):
            self.service.authorize_source_inventory(
                replace(request, source_inventory_sha256="e" * 64),
                source=source,
            )

        first = self.service.authorize_source_inventory(request, source=source)
        replayed = self.service.authorize_source_inventory(request, source=source)

        jobs = SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        self.assertEqual([job.id for job in jobs], [first.sync_job_id])
        self.assertEqual(replayed.sync_job_id, first.sync_job_id)
        self.assertEqual(replayed.authorization_sha256, first.authorization_sha256)
        self.assertEqual(self.gateway.contexts, [])

    def test_pre_job_snapshot_revalidation_resolves_orphaned_authorization(
        self,
    ) -> None:
        discover = _discover_request()
        inspection = self.service.inspect(
            discover,
            snapshot_path=self.snapshot_path,
        )
        request = replace(
            discover,
            source_inventory_sha256=inspection.inventory_sha256,
            confirmation=discover.required_confirmation,
        )
        source = ProfileRecoverySourceInventory(
            discord_user_id=request.discord_user_id,
            app_user_id=inspection.app_user_id,
            account_id=inspection.account_id,
            runtime_id=inspection.runtime_id,
            profile_name=inspection.profile_name,
            target_id=inspection.target_id,
            deck_name=inspection.deck_name,
            model_name=inspection.model_name,
            local_note_count=inspection.local_note_count,
            inventory_sha256=inspection.inventory_sha256,
        )
        before = self.service.revalidate_source_inventory(
            request,
            source=source,
            snapshot_path=self.snapshot_path,
        )
        self.assertEqual(before.recovery_job_id, "")

        authorized = self.service.authorize_source_inventory(request, source=source)
        after = self.service.revalidate_source_inventory(
            request,
            source=source,
            snapshot_path=self.snapshot_path,
        )

        self.assertEqual(after.inspection.inventory_sha256, inspection.inventory_sha256)
        self.assertEqual(after.recovery_job_id, authorized.sync_job_id)
        self.assertEqual(after.recovery_phase, "authorized")
        jobs = SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        self.assertEqual([job.id for job in jobs], [authorized.sync_job_id])

        with sqlite3.connect(self.snapshot_path) as connection:
            connection.execute(
                "UPDATE notes SET flds = ? WHERE id = 1",
                ("changed after authorization\x1f[sound:voice.mp3]",),
            )
        with self.assertRaisesRegex(
            AdministrationConflictError,
            "does not match the trusted handoff",
        ):
            self.service.revalidate_source_inventory(
                request,
                source=source,
                snapshot_path=self.snapshot_path,
            )

    def test_authorize_refuses_destination_assigned_to_another_user(self) -> None:
        request = self._authorized_request()
        with self.unit_of_work.open() as users:
            other = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "120000000000000006",
                "Other User",
            )
            users.accounts.upsert_account(
                replace(
                    _account(other.id),
                    account_id="other-account",
                    anki_runtime_id="recovery-destination",
                    anki_profile_name="OtherProfile",
                )
            )

        with self.assertRaisesRegex(AdministrationConflictError, "assigned"):
            self.service.authorize(request)

    def test_authorize_refuses_another_users_active_destination_reservation(
        self,
    ) -> None:
        first = self.service.authorize(self._authorized_request())
        other_user_id, other_request = self._other_authorized_request()

        with self.assertRaisesRegex(
            AdministrationBusyError,
            "reserved by another active recovery",
        ):
            self.service.authorize(other_request)

        other_account = SqliteAnkiAccountRepository(self.database).account_for_user(
            other_user_id
        )
        jobs = SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        reservation = SqliteServerDownloadRecoveryStore(
            self.database
        ).active_for_destination(
            destination_runtime_id="recovery-destination",
            destination_pvc_name=_DESTINATION_PVC,
        )

        assert other_account is not None
        self.assertEqual(other_account.registration_status, "registered")
        self.assertEqual(other_account.sync_status, "idle")
        self.assertEqual([job.id for job in jobs], [first.sync_job_id])
        self.assertEqual(reservation, first)

    def test_destination_unique_race_maps_to_busy_and_rolls_back_fence(self) -> None:
        first = self.service.authorize(self._authorized_request())
        other_user_id, other_request = self._other_authorized_request()

        with (
            mock.patch.object(
                SqliteServerDownloadRecoveryStore,
                "active_for_destination",
                return_value=None,
            ),
            self.assertRaisesRegex(
                AdministrationBusyError,
                "reserved by another active recovery",
            ),
        ):
            self.service.authorize(other_request)

        other_account = SqliteAnkiAccountRepository(self.database).account_for_user(
            other_user_id
        )
        jobs = SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        receipts = SqliteServerDownloadRecoveryStore(self.database).active_for_user(
            other_user_id
        )

        assert other_account is not None
        self.assertEqual(other_account.registration_status, "registered")
        self.assertEqual(other_account.sync_status, "idle")
        self.assertEqual([job.id for job in jobs], [first.sync_job_id])
        self.assertIsNone(receipts)

    def test_recovery_rejects_changed_destination_reservation_before_gateway(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        other_reservation = replace(
            recovery,
            sync_job_id="other-recovery-job",
            app_user_id=recovery.app_user_id + 1,
            operation_id="other-operation",
        )
        context_count = len(self.gateway.contexts)

        with (
            mock.patch.object(
                SqliteServerDownloadRecoveryStore,
                "active_for_destination",
                side_effect=(recovery, other_reservation),
            ),
            self.assertRaisesRegex(
                AdministrationConflictError,
                "destination reservation changed",
            ),
        ):
            self.service.recover(request, recovery_job_id=recovery.sync_job_id)

        self.assertEqual(len(self.gateway.contexts), context_count)
        self.assertEqual(self.state.download_count, 0)

    def test_recovery_downloads_destination_finishes_media_then_atomically_cuts_over(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertTrue(result.media_complete)
        self.assertEqual(result.referenced_media_count, 1)
        self.assertEqual(result.retrievable_media_count, 1)
        self.assertEqual(self.state.download_count, 1)
        self.assertEqual(
            self.state.download_timeouts,
            [SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS],
        )
        self.assertEqual(
            self.state.media_timeouts,
            [SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS],
        )
        self.assertEqual(self.state.media_reset_count, 1)
        self.assertEqual(self.state.reset_count, 0)
        self.assertEqual(self.state.ordinary_sync_count, 0)
        self.assertEqual(self.state.source_note_ids, tuple(range(1, 31)))
        recovery_context = self.gateway.contexts[-1]
        self.assertEqual(recovery_context.runtime_id, "recovery-destination")
        self.assertEqual(
            recovery_context.profile_load_mode,
            AnkiProfileLoadMode.CREATE_OR_LOAD,
        )

        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "recovery-destination")
        self.assertEqual(account.registration_status, "registered")
        self.assertEqual(account.sync_status, "succeeded")
        profile = self.service.profiles.profile_by_id("default-chinese")
        assert profile is not None
        self.assertEqual(profile.anki_runtime_id, "recovery-destination")
        jobs = SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(
            jobs[0].work_kind, AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
        )
        self.assertEqual(jobs[0].status, "succeeded")
        receipt = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert receipt is not None
        self.assertNotIn("voice.mp3", receipt.result_json)
        self.assertNotIn("media_sync_job_id", receipt.result_json)

    def test_completed_recovery_is_one_time_then_ordinary_sync_uses_destination(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(self.state.download_count, 1)
        with self.assertRaisesRegex(
            AdministrationConflictError,
            "already uses the recovery destination",
        ):
            self.service.authorize(request)

        queue = SqliteAnkiUserSyncQueueRepository(self.database)
        ordinary = queue.enqueue(
            app_user_id=self.app_user.id,
            profile_count=1,
            require_registered=True,
        )
        claimed = queue.claim_next()
        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )

        self.assertIsNotNone(claimed)
        assert claimed is not None and account is not None
        self.assertEqual(claimed.id, ordinary.id)
        self.assertEqual(claimed.work_kind, AnkiUserSyncWorkKind.ACCOUNT)
        self.assertEqual(account.anki_runtime_id, "recovery-destination")
        self.assertEqual(self.state.download_count, 1)
        jobs = {job.id: job for job in queue.list_jobs()}
        self.assertEqual(
            jobs[recovery.sync_job_id].work_kind,
            AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY,
        )
        self.assertEqual(jobs[ordinary.id].work_kind, AnkiUserSyncWorkKind.ACCOUNT)

    def test_large_download_audits_notes_in_bounded_batches(self) -> None:
        self.state.destination_note_ids = tuple(range(1, 3_006))
        self.state.destination_card_ids = tuple(range(10_001, 14_511))
        self.state.destination_target_card_ids = tuple(range(10_001, 14_002))
        discover = replace(
            _discover_request(),
            minimum_authoritative_card_count=4_000,
        )
        inspection = self.service.inspect(
            discover,
            snapshot_path=self.snapshot_path,
        )
        request = replace(
            discover,
            source_inventory_sha256=inspection.inventory_sha256,
            authorization_sha256=inspection.authorization_sha256,
            confirmation=discover.required_confirmation,
        )
        recovery = self.service.authorize(request)

        original_renew = SqliteAnkiUserSyncQueueRepository.renew_lease
        with mock.patch.object(
            SqliteAnkiUserSyncQueueRepository,
            "renew_lease",
            autospec=True,
            side_effect=original_renew,
        ) as renew_lease:
            result = self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        self.assertEqual(result.inspection.local_note_count, 3_005)
        self.assertEqual(result.inspection.local_card_count, 4_510)
        self.assertEqual(result.inspection.target_card_count, 4_001)
        self.assertEqual(len(self.state.notes_info_batches), 93)
        self.assertTrue(all(1 <= size <= 100 for size in self.state.notes_info_batches))
        self.assertEqual(sum(self.state.notes_info_batches), 3 * 3_005)
        self.assertEqual(len(self.state.cards_info_batches), 92)
        self.assertTrue(all(1 <= size <= 100 for size in self.state.cards_info_batches))
        self.assertEqual(sum(self.state.cards_info_batches), 2 * 4_510)
        self.assertGreaterEqual(
            renew_lease.call_count,
            len(self.state.notes_info_batches),
        )

    def test_recovery_rejects_collection_proof_that_allows_upload(self) -> None:
        proof = _recovery_sync_proof(AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION)
        self.state.collection_proof = replace(
            proof,
            result={
                **proof.result,
                "sync_output": {
                    **proof.result["sync_output"],
                    "upload": True,
                },
            },
        )
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "incomplete server-download proof",
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        self.assertEqual(self.state.ordinary_sync_count, 0)
        self.assertEqual(self.state.media_timeouts, [])

    def test_recovery_rejects_media_proof_without_download_completion(self) -> None:
        proof = _recovery_sync_proof(AnkiSyncMode.SERVER_DOWNLOAD_MEDIA)
        self.state.media_proof = replace(
            proof,
            result={
                **proof.result,
                "sync_output": {
                    **proof.result["sync_output"],
                    "media_download_completed": False,
                },
            },
        )
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "incomplete server-download proof",
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        self.assertEqual(self.state.download_count, 1)
        self.assertEqual(self.state.ordinary_sync_count, 0)

    def test_recovery_rejects_noncanonical_local_media_reset_proof(self) -> None:
        self.state.media_reset_proof = {
            "local_media_empty": True,
            "local_media_reset": True,
            "media_database_removed": True,
            "network_accessed": True,
        }
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "local-media reset proof",
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        persisted = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert persisted is not None
        self.assertEqual(
            persisted.phase,
            ServerDownloadRecoveryPhase.COLLECTION_DOWNLOADED,
        )
        self.assertEqual(self.state.media_timeouts, [])

    def test_recovery_rejects_noncanonical_media_proof(self) -> None:
        proof = _recovery_sync_proof(AnkiSyncMode.SERVER_DOWNLOAD_MEDIA)
        self.state.media_proof = replace(
            proof,
            result={
                **proof.result,
                "sync_output": {
                    **proof.result["sync_output"],
                    "unexpected": True,
                },
            },
        )
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "incomplete server-download proof",
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        self.assertEqual(self.state.download_count, 1)
        self.assertEqual(self.state.ordinary_sync_count, 0)

    def test_recovery_cutover_does_not_change_another_primary_user(self) -> None:
        with self.unit_of_work.open() as users:
            other = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "120000000000000006",
                "Other User",
            )
            other_account = replace(
                _account(other.id),
                account_id="other-account",
                anki_profile_name="OtherProfile",
            )
            users.accounts.upsert_account(other_account)
            other_target = replace(
                _target(other_account, other.id),
                target_id="other-chinese",
                display_name="Other Chinese",
            )
            users.targets.upsert_target(other_target)
            users.targets.select_target(other.id, other_target.target_id)
            other_job = users.sync_queue.enqueue(
                app_user_id=other.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
        before = SqliteAnkiAccountRepository(self.database).account_for_user(other.id)
        assert before is not None
        before_target = SqliteStudyTargetRepository(self.database).selected_target(
            other.id
        )
        before_job = next(
            job
            for job in SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
            if job.id == other_job.id
        )
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        self.service.recover(request, recovery_job_id=recovery.sync_job_id)

        observed = SqliteAnkiAccountRepository(self.database).account_for_user(other.id)
        self.assertEqual(observed, before)
        self.assertEqual(
            SqliteStudyTargetRepository(self.database).selected_target(other.id),
            before_target,
        )
        observed_job = next(
            job
            for job in SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
            if job.id == other_job.id
        )
        self.assertEqual(observed_job, before_job)

    def test_recovery_cutover_discards_only_owned_superseded_mutations(self) -> None:
        ready = PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)
        with self.unit_of_work.open() as users:
            target_pending_job = users.sync_queue.enqueue(
                app_user_id=self.app_user.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            target_media_job = users.sync_queue.enqueue(
                app_user_id=self.app_user.id,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
            target_unrelated_job = users.sync_queue.enqueue(
                app_user_id=self.app_user.id,
                work_kind=AnkiUserSyncWorkKind.ACCOUNT,
            )
            users.mutation_outcomes.record(
                pending_mutation(
                    MutationIdentity("target-pending-mutation"),
                    pre_sync=ready,
                ),
                app_user_id=self.app_user.id,
                operation_name="add_card",
                sync_job_id=target_pending_job.id,
            )
            users.mutation_outcomes.record(
                replace(
                    pending_mutation(
                        MutationIdentity("target-media-mutation"),
                        pre_sync=ready,
                    ),
                    sync=PostWriteSyncOutcome(
                        PostWriteSyncState.MEDIA_PENDING,
                        sync_job_id=target_media_job.id,
                    ),
                ),
                app_user_id=self.app_user.id,
                operation_name="edit_card",
                sync_job_id=target_media_job.id,
            )
            users.mutation_outcomes.record(
                pending_mutation(
                    MutationIdentity("target-orphaned-mutation"),
                    pre_sync=ready,
                ),
                app_user_id=self.app_user.id,
                operation_name="add_card",
            )
            other = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                "120000000000000006",
                "Other User",
            )
            other_account = replace(
                _account(other.id),
                account_id="other-account",
                anki_profile_name="OtherProfile",
            )
            users.accounts.upsert_account(other_account)
            other_job = users.sync_queue.enqueue(
                app_user_id=other.id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            users.mutation_outcomes.record(
                pending_mutation(
                    MutationIdentity("other-pending-mutation"),
                    pre_sync=ready,
                ),
                app_user_id=other.id,
                operation_name="add_card",
                sync_job_id=other_job.id,
            )

        request = self._authorized_request()
        recovery = self.service.authorize(request)
        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        queue = {
            job.id: job
            for job in SqliteAnkiUserSyncQueueRepository(self.database).list_jobs()
        }
        outcomes = SqliteCommittedMutationOutcomeStore(self.database)
        target_pending = outcomes.outcome_by_id("target-pending-mutation")
        target_media = outcomes.outcome_by_id("target-media-mutation")
        target_orphaned = outcomes.outcome_by_id("target-orphaned-mutation")
        other_pending = outcomes.outcome_by_id("other-pending-mutation")
        assert target_pending is not None
        assert target_media is not None
        assert target_orphaned is not None
        assert other_pending is not None
        self.assertEqual(queue[target_pending_job.id].status, "superseded")
        self.assertEqual(queue[target_media_job.id].status, "superseded")
        self.assertEqual(queue[target_unrelated_job.id].status, "pending")
        self.assertEqual(queue[other_job.id].status, "pending")
        self.assertEqual(
            target_pending.sync_state,
            PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
        )
        self.assertEqual(
            target_media.sync_state,
            PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
        )
        self.assertEqual(
            target_orphaned.sync_state,
            PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
        )
        self.assertEqual(other_pending.sync_state, PostWriteSyncState.PENDING.value)
        self.assertEqual(result.superseded_sync_job_count, 2)
        self.assertEqual(result.discarded_mutation_count, 3)

    def test_media_failure_resumes_without_redownloading_collection(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        self.state.media_failures_remaining = 1

        with self.assertRaisesRegex(RuntimeError, "media interrupted"):
            self.service.recover(request, recovery_job_id=recovery.sync_job_id)

        persisted = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert persisted is not None
        self.assertEqual(persisted.phase, ServerDownloadRecoveryPhase.MEDIA_PENDING)
        self.assertEqual(self.state.download_count, 1)
        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "primary")
        self.assertEqual(account.registration_status, "maintenance")

        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(self.state.download_count, 1)
        self.assertEqual(len(self.state.media_timeouts), 2)
        self.assertEqual(self.state.media_reset_count, 1)

    def test_crash_after_reset_before_transition_repeats_only_safe_reset(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with (
            mock.patch.object(
                SqliteServerDownloadRecoveryStore,
                "mark_media_pending",
                side_effect=RuntimeError("crash after media reset"),
            ),
            self.assertRaisesRegex(RuntimeError, "crash after media reset"),
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

        persisted = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert persisted is not None
        self.assertEqual(
            persisted.phase,
            ServerDownloadRecoveryPhase.COLLECTION_DOWNLOADED,
        )
        self.assertEqual(self.state.media_reset_count, 1)
        self.assertEqual(self.state.media_timeouts, [])

        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(self.state.media_reset_count, 2)
        self.assertEqual(len(self.state.media_timeouts), 1)

    def test_missing_referenced_media_blocks_cutover_in_media_pending(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        self.state.missing_media = True

        with self.assertRaisesRegex(AdministrationConflictError, "missing"):
            self.service.recover(request, recovery_job_id=recovery.sync_job_id)

        persisted = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert persisted is not None
        self.assertEqual(persisted.phase, ServerDownloadRecoveryPhase.MEDIA_PENDING)
        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "primary")
        self.assertEqual(account.registration_status, "maintenance")

    def test_final_transaction_failure_keeps_source_and_reuses_collection(
        self,
    ) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        with self.database.connect() as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_recovery_completion_audit
                BEFORE INSERT ON audit_events
                WHEN NEW.event_type = 'administration.profile_recovery.completed'
                BEGIN
                    SELECT RAISE(ABORT, 'audit unavailable');
                END
                """
            )

        with self.assertRaisesRegex(sqlite3.IntegrityError, "audit unavailable"):
            self.service.recover(request, recovery_job_id=recovery.sync_job_id)

        account = SqliteAnkiAccountRepository(self.database).account_for_user(
            self.app_user.id
        )
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "primary")
        receipt = SqliteServerDownloadRecoveryStore(self.database).recovery_for_job(
            recovery.sync_job_id, app_user_id=self.app_user.id
        )
        assert receipt is not None
        self.assertEqual(receipt.phase, ServerDownloadRecoveryPhase.MEDIA_PENDING)
        self.assertEqual(self.state.download_count, 1)

        with self.database.connect() as connection:
            connection.execute("DROP TRIGGER reject_recovery_completion_audit")
        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(self.state.download_count, 1)
        self.assertEqual(self.state.media_reset_count, 1)

    def test_completed_replay_reaudits_without_redownloading_destination(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        first = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )
        context_count = len(self.gateway.contexts)
        classified = self.service.classify_source_snapshot_revalidation(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        replay = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(replay, first)
        self.assertEqual(classified.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(len(self.gateway.contexts), context_count + 1)
        verification = self.gateway.contexts[-1]
        self.assertEqual(
            verification.operation_name,
            ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
        )
        self.assertEqual(verification.access_mode, AnkiOperationAccessMode.READ_ONLY)
        self.assertEqual(verification.runtime_id, "recovery-destination")
        self.assertEqual(
            verification.profile_load_mode,
            AnkiProfileLoadMode.EXISTING_ONLY,
        )
        self.assertEqual(self.state.download_count, 1)

    def test_completed_replay_rejects_destination_changed_after_audit(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        self.service.recover(request, recovery_job_id=recovery.sync_job_id)
        self.state.destination_card_ids = (*self.state.destination_card_ids, 999)

        with self.assertRaisesRegex(
            AdministrationConflictError,
            "changed after its download checkpoint",
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

    def test_completed_replay_binds_collection_content_and_definitions(self) -> None:
        request = self._authorized_request()
        recovery = self.service.authorize(request)
        self.service.recover(request, recovery_job_id=recovery.sync_job_id)
        mutations = (
            ("note fields", "note_expression", "changed card content"),
            ("note tags", "note_tags", ("changed-tag",)),
            ("card scheduling", "card_due", 99),
            (
                "model templates",
                "model_templates",
                {"Recognition": {"Front": "changed", "Back": "changed"}},
            ),
            (
                "deck config",
                "deck_config",
                {"id": 1, "name": "Default", "new": {"perDay": 999}},
            ),
        )

        for label, attribute, changed in mutations:
            original = getattr(self.state, attribute)
            with self.subTest(label=label):
                setattr(self.state, attribute, changed)
                with self.assertRaisesRegex(
                    AdministrationConflictError,
                    "changed after its download checkpoint",
                ):
                    self.service.recover(
                        request,
                        recovery_job_id=recovery.sync_job_id,
                    )
                setattr(self.state, attribute, original)

    def test_referenced_media_audit_retrieves_one_bounded_file_at_a_time(
        self,
    ) -> None:
        self.state.referenced_media_filenames = tuple(
            f"voice-{index:02d}.mp3" for index in range(30)
        )
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        result = self.service.recover(
            request,
            recovery_job_id=recovery.sync_job_id,
        )

        self.assertEqual(result.referenced_media_count, 30)
        self.assertEqual(result.retrievable_media_count, 30)
        self.assertEqual(
            self.state.media_retrieval_filenames,
            sorted(self.state.referenced_media_filenames),
        )

    def test_referenced_media_audit_rejects_oversized_file(self) -> None:
        self.state.media_encoded_content = base64.b64encode(b"12345").decode("ascii")
        request = self._authorized_request()
        recovery = self.service.authorize(request)

        with (
            mock.patch(
                "anki_builder_app.administration.profile_recovery."
                "_MAX_MEDIA_FILE_BASE64_CHARACTERS",
                4,
            ),
            mock.patch(
                "anki_builder_app.administration.profile_recovery."
                "_MAX_MEDIA_FILE_BYTES",
                4,
            ),
            self.assertRaisesRegex(
                AdministrationConflictError,
                "exceeds the audit size limit",
            ),
        ):
            self.service.recover(
                request,
                recovery_job_id=recovery.sync_job_id,
            )

    def _authorized_request(self) -> ProfileRecoveryRequest:
        discover = _discover_request()
        inspection = self.service.inspect(
            discover,
            snapshot_path=self.snapshot_path,
        )
        return replace(
            discover,
            source_inventory_sha256=inspection.inventory_sha256,
            authorization_sha256=inspection.authorization_sha256,
            confirmation=discover.required_confirmation,
        )

    def _other_authorized_request(self) -> tuple[int, ProfileRecoveryRequest]:
        discord_user_id = 234_567_890_123_456_789
        with self.unit_of_work.open() as users:
            other = users.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(discord_user_id),
                "Other Recovery User",
            )
            account = users.accounts.upsert_account(
                replace(
                    _account(other.id),
                    account_id="other-recovery-account",
                    display_label="Other Recovery User",
                    anki_profile_name="OtherRecoveryProfile",
                )
            )
            target = replace(
                _target(account, other.id),
                target_id="other-chinese",
                display_name="Other Chinese",
            )
            users.targets.upsert_target(target)
            users.targets.select_target(other.id, target.target_id)
        discover = replace(
            _discover_request(),
            discord_user_id=discord_user_id,
            expected_profile_name=account.anki_profile_name,
            expected_target_id=target.target_id,
        )
        inspection = self.service.inspect(
            discover,
            snapshot_path=self.snapshot_path,
        )
        return other.id, replace(
            discover,
            source_inventory_sha256=inspection.inventory_sha256,
            authorization_sha256=inspection.authorization_sha256,
            confirmation=discover.required_confirmation,
        )


class _Gateway:
    def __init__(self, state: "_AnkiState") -> None:
        self.state = state
        self.contexts: list[object] = []

    @contextmanager
    def open_session(self, context):
        self.contexts.append(context)
        source = context.runtime_id == "primary"
        yield _Client(self.state, source=source)


class _AnkiState:
    def __init__(self) -> None:
        self.source_note_ids = tuple(range(1, 31))
        self.source_card_ids = tuple(range(101, 131))
        self.source_target_card_ids = tuple(range(101, 118))
        self.destination_note_ids = (1, 2)
        self.destination_card_ids = (10, 11, 12)
        self.destination_target_card_ids = (10, 11, 12)
        self.destination_downloaded = False
        self.download_count = 0
        self.download_timeouts: list[float] = []
        self.media_timeouts: list[float] = []
        self.media_failures_remaining = 0
        self.media_reset_count = 0
        self.media_reset_failures_remaining = 0
        self.missing_media = False
        self.notes_info_batches: list[int] = []
        self.cards_info_batches: list[int] = []
        self.media_retrieval_filenames: list[str] = []
        self.referenced_media_filenames = ("voice.mp3",)
        self.media_encoded_content = base64.b64encode(b"audio bytes").decode("ascii")
        self.note_expression = "canonical card content"
        self.note_tags = ("recovered",)
        self.card_due = 7
        self.model_templates: dict[str, object] = {
            "Recognition": {
                "Front": "{{Expression}}",
                "Back": "{{Audio}}",
            }
        }
        self.model_styling: dict[str, object] = {"css": ".card { color: black; }"}
        self.deck_config: dict[str, object] = {
            "id": 1,
            "name": "Default",
            "new": {"perDay": 20},
        }
        self.reset_count = 0
        self.ordinary_sync_count = 0
        self.collection_proof: AnkiSyncResult | None = None
        self.media_proof: AnkiSyncResult | None = None
        self.media_reset_proof: object | None = None


class _Client:
    def __init__(self, state: _AnkiState, *, source: bool) -> None:
        self.state = state
        self.source = source

    def invoke(self, action, params=None, **kwargs):
        del kwargs
        if action == "findNotes":
            if self.source:
                return list(self.state.source_note_ids)
            return (
                list(self.state.destination_note_ids)
                if self.state.destination_downloaded
                else []
            )
        if action == "findCards":
            if self.source:
                query = (params or {}).get("query", "")
                return (
                    list(self.state.source_target_card_ids)
                    if query
                    else list(self.state.source_card_ids)
                )
            if not self.state.destination_downloaded:
                return []
            return list(
                self.state.destination_target_card_ids
                if (params or {}).get("query", "")
                else self.state.destination_card_ids
            )
        if action == "deckNamesAndIds":
            return (
                {"Chinese": 10}
                if (self.source or self.state.destination_downloaded)
                else {}
            )
        if action == "modelNames":
            return (
                ["Chinese JSON Vocab+++"]
                if (self.source or self.state.destination_downloaded)
                else []
            )
        if action == "notesInfo":
            self.state.notes_info_batches.append(len((params or {})["notes"]))
            return [
                {
                    "noteId": note_id,
                    "modelName": "Chinese JSON Vocab+++",
                    "tags": list(self.state.note_tags),
                    "fields": {
                        "Audio": {
                            "order": 1,
                            "value": "".join(
                                f"[sound:{filename}]"
                                for filename in self.state.referenced_media_filenames
                            ),
                        },
                        "Expression": {
                            "order": 0,
                            "value": self.state.note_expression,
                        },
                    },
                }
                for note_id in (params or {})["notes"]
            ]
        if action == "cardsInfo":
            card_ids = list((params or {})["cards"])
            self.state.cards_info_batches.append(len(card_ids))
            destination_notes = self.state.destination_note_ids
            return [
                {
                    "cardId": card_id,
                    "data": "",
                    "deckName": "Chinese",
                    "due": self.state.card_due,
                    "factor": 2500,
                    "flags": 0,
                    "interval": 14,
                    "lapses": 1,
                    "left": 0,
                    "modelName": "Chinese JSON Vocab+++",
                    "note": destination_notes[
                        (card_id - min(self.state.destination_card_ids))
                        % len(destination_notes)
                    ],
                    "ord": 0,
                    "originalDeckName": "",
                    "originalDue": 0,
                    "queue": 2,
                    "reps": 12,
                    "type": 2,
                }
                for card_id in card_ids
            ]
        if action == "modelFieldNames":
            return ["Expression", "Audio"]
        if action == "modelTemplates":
            return self.state.model_templates
        if action == "modelStyling":
            return self.state.model_styling
        if action == "getDeckConfig":
            return self.state.deck_config
        if action == "getMediaFilesNames":
            return (
                []
                if self.state.missing_media
                else list(self.state.referenced_media_filenames)
            )
        if action == "retrieveMediaFile":
            filename = str((params or {})["filename"])
            self.state.media_retrieval_filenames.append(filename)
            return self.state.media_encoded_content
        if action == "ankiBuilderExportSyncState":
            return {"hostNum": 5, "syncKey": "refreshed"}
        if action == "ankiBuilderSyncInfo":
            return {"configured": True}
        if action == "ankiBuilderResetRegistration":
            self.state.reset_count += 1
            raise AssertionError("source-preserving recovery must never reset")
        raise AssertionError(f"unexpected action: {action}")

    def download_full_sync(self, *, timeout_seconds: float) -> None:
        del timeout_seconds
        raise AssertionError(
            "recovery must use the dedicated collection-download capability"
        )

    def download_recovery_collection(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        self.state.download_count += 1
        self.state.download_timeouts.append(timeout_seconds)
        self.state.destination_downloaded = True
        return self.state.collection_proof or _recovery_sync_proof(
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION
        )

    def download_recovery_media(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        self.state.media_timeouts.append(timeout_seconds)
        if self.state.media_failures_remaining:
            self.state.media_failures_remaining -= 1
            raise RuntimeError("media interrupted")
        return self.state.media_proof or _recovery_sync_proof(
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA
        )

    def reset_recovery_media(self) -> object:
        self.state.media_reset_count += 1
        if self.state.media_reset_failures_remaining:
            self.state.media_reset_failures_remaining -= 1
            raise RuntimeError("media reset interrupted")
        return self.state.media_reset_proof or {
            "local_media_empty": True,
            "local_media_reset": True,
            "media_database_removed": True,
            "network_accessed": False,
        }

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        del include_media, timeout_seconds
        self.state.ordinary_sync_count += 1
        raise AssertionError("recovery has no ordinary collection sync")


def _discovery_snapshot(path: Path) -> None:
    models = json.dumps(
        {
            "30": {
                "id": 30,
                "name": "Chinese JSON Vocab+++",
                "css": ".card{}",
                "flds": [
                    {"name": "Expression", "ord": 0},
                    {"name": "Audio", "ord": 1},
                ],
                "tmpls": [
                    {
                        "name": "Recognition",
                        "ord": 0,
                        "qfmt": "{{Expression}}",
                        "afmt": "{{Audio}}",
                    }
                ],
            }
        },
        separators=(",", ":"),
    )
    decks = json.dumps(
        {
            "10": {"id": 10, "name": "Chinese", "conf": 1},
            "20": {"id": 20, "name": "Other", "conf": 1},
        },
        separators=(",", ":"),
    )
    dconf = json.dumps(
        {"1": {"id": 1, "name": "Default", "new": {"perDay": 20}}},
        separators=(",", ":"),
    )
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE col ("
            "id INTEGER PRIMARY KEY, ver INTEGER NOT NULL, "
            "models TEXT NOT NULL, decks TEXT NOT NULL, dconf TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO col VALUES (1, 11, ?, ?, ?)",
            (models, decks, dconf),
        )
        connection.execute(
            "CREATE TABLE notes ("
            "id INTEGER PRIMARY KEY, mid INTEGER NOT NULL, "
            "tags TEXT NOT NULL, flds TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE cards ("
            "id INTEGER PRIMARY KEY, nid INTEGER NOT NULL, did INTEGER NOT NULL, "
            "ord INTEGER NOT NULL, type INTEGER NOT NULL, queue INTEGER NOT NULL, "
            "due INTEGER NOT NULL, ivl INTEGER NOT NULL, factor INTEGER NOT NULL, "
            "reps INTEGER NOT NULL, lapses INTEGER NOT NULL, left INTEGER NOT NULL, "
            "odue INTEGER NOT NULL, odid INTEGER NOT NULL, flags INTEGER NOT NULL, "
            "data TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO notes (id, mid, tags, flds) VALUES (?, 30, ?, ?)",
            (
                (
                    note_id,
                    " recovered ",
                    f"word-{note_id}\x1f[sound:voice.mp3]",
                )
                for note_id in range(1, 31)
            ),
        )
        connection.executemany(
            "INSERT INTO cards ("
            "id, nid, did, ord, type, queue, due, ivl, factor, reps, lapses, "
            "left, odue, odid, flags, data) "
            "VALUES (?, ?, ?, 0, 2, 2, ?, 14, 2500, 12, 1, 0, 0, 0, 0, '')",
            (
                (
                    card_id,
                    card_id - 100,
                    10 if card_id <= 117 else 20,
                    card_id - 100,
                )
                for card_id in range(101, 131)
            ),
        )


def _recovery_sync_proof(
    mode: AnkiSyncMode,
) -> AnkiSyncResult:
    if mode is AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION:
        output = {
            "collection_blocked_upload_request_count": 0,
            "collection_download_request_count": 1,
            "collection_transport_transcript_sha256": "0" * 64,
            "collection_upload_request_count": 0,
            "download_only_transport": "loopback-collection-route-allowlist-v1",
            "full_download_completed": True,
            "ordinary_sync": False,
            "upload": False,
        }
    elif mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
        output = {
            "download_only_transport": "loopback-media-route-allowlist-v1",
            "local_media_empty_before_sync": False,
            "local_media_reset": False,
            "local_pending_upload_count": 0,
            "media_begin_request_count": 1,
            "media_blocked_upload_request_count": 0,
            "media_changes_request_count": 1,
            "media_download_completed": True,
            "media_download_request_count": 0,
            "media_sanity_request_count": 0,
            "media_transport_transcript_sha256": "a" * 64,
            "media_upload_request_count": 0,
            "ordinary_sync": False,
            "terminal_media_progress": {
                "added": "",
                "checked": "",
                "removed": "",
            },
            "upload": False,
        }
    else:
        raise ValueError("unsupported recovery proof mode")
    return AnkiSyncResult(
        job_id=f"test-{mode.value}",
        mode=mode,
        result={"mode": mode.value, "sync_output": output},
    )


def _discover_request() -> ProfileRecoveryRequest:
    return ProfileRecoveryRequest(
        discord_user_id=_DISCORD_USER_ID,
        expected_profile_name="AnkiBuilderRecovery",
        expected_target_id="default-chinese",
        expected_deck_name="Chinese",
        expected_local_note_count=30,
        minimum_authoritative_card_count=3,
        destination_runtime_id="recovery-destination",
        destination_pvc_name=_DESTINATION_PVC,
    )


def _source_inventory_request() -> ProfileRecoveryRequest:
    request = _discover_request()
    return replace(
        request,
        source_inventory_sha256="d" * 64,
        confirmation=request.required_confirmation,
    )


def _source_inventory(app_user_id: int) -> ProfileRecoverySourceInventory:
    return ProfileRecoverySourceInventory(
        discord_user_id=_DISCORD_USER_ID,
        app_user_id=app_user_id,
        account_id="recovery-account",
        runtime_id="primary",
        profile_name="AnkiBuilderRecovery",
        target_id="default-chinese",
        deck_name="Chinese",
        model_name="Chinese JSON Vocab+++",
        local_note_count=30,
        inventory_sha256="d" * 64,
    )


def _account(app_user_id: int) -> AnkiAccount:
    return AnkiAccount(
        account_id="recovery-account",
        app_user_id=app_user_id,
        display_label="Recovery User",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderRecovery",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json='{"hostNum":4,"syncKey":"private"}',
        created_at="",
        updated_at="",
    )


def _target(account: AnkiAccount, app_user_id: int) -> StudyTarget:
    return StudyTarget(
        target_id="default-chinese",
        app_user_id=app_user_id,
        anki_account_id=account.account_id,
        display_name="Chinese",
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        deck_name="Chinese",
        lookup_deck_name="",
        model_name="Chinese JSON Vocab+++",
        enabled=True,
        default_for_language=True,
        guild_id=None,
        channel_id=None,
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
