"""Focused persistence tests for dedicated-destination profile recovery."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.helpers.canonical_users import (
    CanonicalUserAdapters,
    canonical_user_adapters,
)

from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
    SERVER_DOWNLOAD_RECOVERY_LEASE_MARGIN_SECONDS,
    SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS,
    AnkiUserSyncFailure,
    AnkiUserSyncLeaseLostError,
    AnkiUserSyncWorkKind,
    ServerDownloadRecoveryPhase,
    ServerDownloadRecoveryRecord,
    ordered_identifier_set_sha256,
)
from anki_builder_app.user_sync.repository import (
    SqliteAnkiUserSyncQueueRepository,
)
from anki_builder_app.user_sync.server_download_recovery_repository import (
    SqliteServerDownloadRecoveryStore,
)
from anki_builder_app.users import AnkiAccount, AnkiRuntime

_DISCORD_USER_ID = 120000000000000005
_REGISTRATION_DIGEST = "a" * 64
_TARGET_DIGEST = "b" * 64
_AUTHORIZATION_DIGEST = "c" * 64
_SOURCE_INVENTORY_DIGEST = "d" * 64
_COLLECTION_DIGEST = "e" * 64
_MEDIA_DIGEST = "f" * 64
_DESTINATION_PVC = "fixture-anki-volume"


class ServerDownloadRecoveryRepositoryTests(unittest.TestCase):
    def test_active_recovery_projects_exact_gateway_destination_authority(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            recovery = _authorize(users, app_user_id, account, target)

            authorization = SqliteServerDownloadRecoveryStore(
                users.database
            ).active_destination_authorization(app_user_id)

        assert authorization is not None
        self.assertEqual(authorization.schema_version, 2)
        self.assertEqual(authorization.operation_id, recovery.operation_id)
        self.assertEqual(authorization.maintenance_owner, recovery.maintenance_owner)
        self.assertEqual(authorization.account_id, recovery.account_id)
        self.assertEqual(authorization.source_runtime_id, "primary")
        self.assertEqual(authorization.destination_runtime_id, "recovery-destination")
        self.assertEqual(authorization.profile_name, recovery.profile_name)
        self.assertEqual(authorization.target_id, recovery.target_id)
        self.assertEqual(authorization.phase, "authorized")

    def test_active_destination_lookup_matches_either_reserved_key(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            recovery = _authorize(users, app_user_id, account, target)
            store = SqliteServerDownloadRecoveryStore(users.database)

            by_runtime = store.active_for_destination(
                destination_runtime_id="recovery-destination",
                destination_pvc_name="different-pvc",
            )
            by_pvc = store.active_for_destination(
                destination_runtime_id="different-runtime",
                destination_pvc_name=_DESTINATION_PVC,
            )
            missing = store.active_for_destination(
                destination_runtime_id="different-runtime",
                destination_pvc_name="different-pvc",
            )

        self.assertEqual(by_runtime, recovery)
        self.assertEqual(by_pvc, recovery)
        self.assertIsNone(missing)

    def test_cross_user_destination_constraint_is_typed_and_atomic(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            first = _authorize(users, app_user_id, account, target)
            other_user_id, other_account, other_target = _add_prepared_user(
                users,
                discord_user_id=120000000000000006,
                suffix="other",
            )

            with self.assertRaisesRegex(
                AnkiUserSyncLeaseLostError,
                "destination is reserved",
            ):
                _authorize(
                    users,
                    other_user_id,
                    other_account,
                    other_target,
                    discord_user_id=120000000000000006,
                    operation_id="operation-other",
                )

            persisted_account = users.accounts.account_for_user(other_user_id)
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            reservation = SqliteServerDownloadRecoveryStore(
                users.database
            ).active_for_destination(
                destination_runtime_id="recovery-destination",
                destination_pvc_name=_DESTINATION_PVC,
            )

        assert persisted_account is not None
        self.assertEqual(persisted_account.registration_status, "registered")
        self.assertEqual(persisted_account.sync_status, "idle")
        self.assertEqual([job.id for job in jobs], [first.sync_job_id])
        self.assertEqual(reservation, first)

    def test_authorization_defers_user_only_supersession_until_cutover(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            pending_account = queue.enqueue(app_user_id=app_user_id)
            pending_mutation = queue.enqueue(
                app_user_id=app_user_id,
                work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            )
            other = users.identities.ensure_user_for_identity(
                "discord", "120000000000000006", "Other User"
            )
            other_pending = queue.enqueue(app_user_id=other.id)

            recovery = _authorize(users, app_user_id, account, target)
            before = {job.id: job for job in queue.list_jobs()}
            self.assertEqual(before[pending_account.id].status, "pending")
            self.assertEqual(before[pending_mutation.id].status, "pending")

            claimed = queue.claim_server_download_recovery(
                recovery.sync_job_id,
                app_user_id=app_user_id,
            )
            assert claimed is not None
            recovery = _advance_to_media(users, recovery, claimed)
            superseded = queue.supersede_pending_for_server_download_recovery(
                claimed,
                lease_token=claimed.lease_token,
            )
            after = {job.id: job for job in queue.list_jobs()}

        self.assertEqual(superseded, (pending_mutation.id,))
        self.assertEqual(after[pending_account.id].status, "pending")
        self.assertEqual(after[pending_mutation.id].status, "superseded")
        self.assertEqual(after[other_pending.id].status, "pending")
        self.assertEqual(recovery.phase, ServerDownloadRecoveryPhase.MEDIA_PENDING)

    def test_exact_claim_uses_one_hour_lease_and_generic_claim_skips_it(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            recovery = _authorize(users, app_user_id, account, target)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)

            self.assertIsNone(queue.claim_next())
            claimed_at = datetime.now(UTC)
            claimed = queue.claim_server_download_recovery(
                recovery.sync_job_id,
                app_user_id=app_user_id,
            )

        assert claimed is not None
        expires = datetime.fromisoformat(claimed.lease_expires_at)
        self.assertGreaterEqual((expires - claimed_at).total_seconds(), 3590)
        self.assertLessEqual((expires - claimed_at).total_seconds(), 3610)
        self.assertEqual(
            SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS,
            SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS
            + SERVER_DOWNLOAD_RECOVERY_LEASE_MARGIN_SECONDS,
        )
        self.assertGreaterEqual(
            SERVER_DOWNLOAD_RECOVERY_LEASE_MARGIN_SECONDS,
            15 * 60,
        )

    def test_media_pending_resume_does_not_regress_collection_checkpoint(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            recovery = _authorize(users, app_user_id, account, target)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            claimed = queue.claim_server_download_recovery(
                recovery.sync_job_id,
                app_user_id=app_user_id,
            )
            assert claimed is not None
            media_pending = _advance_to_media(users, recovery, claimed)
            queue.fail_server_download_recovery(
                claimed,
                AnkiUserSyncFailure(
                    message="media interrupted",
                    error_code="deadline_exceeded",
                    error_type="AnkiSyncError",
                    retryable=True,
                ),
            )
            store = SqliteServerDownloadRecoveryStore(users.database)
            resumed = store.resume(
                media_pending,
                registration_state_sha256=_REGISTRATION_DIGEST,
                target_snapshot_sha256=_TARGET_DIGEST,
                authorization_sha256=_AUTHORIZATION_DIGEST,
            )

        self.assertEqual(resumed.phase, ServerDownloadRecoveryPhase.MEDIA_PENDING)
        self.assertEqual(resumed.collection_inventory_sha256, _COLLECTION_DIGEST)
        self.assertEqual(resumed.collection_note_count, 2)
        self.assertEqual(resumed.collection_card_count, 3)

    def test_completion_requires_equal_full_media_audit(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            recovery = _authorize(users, app_user_id, account, target)
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            claimed = queue.claim_server_download_recovery(
                recovery.sync_job_id,
                app_user_id=app_user_id,
            )
            assert claimed is not None
            media_pending = _advance_to_media(users, recovery, claimed)
            store = SqliteServerDownloadRecoveryStore(users.database)

            with self.assertRaisesRegex(ValueError, "incomplete"):
                store.complete(
                    media_pending,
                    lease_token=claimed.lease_token,
                    registration_state_sha256=_REGISTRATION_DIGEST,
                    target_snapshot_sha256=_TARGET_DIGEST,
                    media_inventory_sha256=_MEDIA_DIGEST,
                    referenced_media_count=2,
                    retrievable_media_count=1,
                    result_json=_result_json(),
                )

            with users.unit_of_work.open() as unit_of_work:
                unit_of_work.sync_queue.supersede_pending_for_server_download_recovery(
                    claimed,
                    lease_token=claimed.lease_token,
                )
                completed = unit_of_work.server_download_recoveries.complete(
                    media_pending,
                    lease_token=claimed.lease_token,
                    registration_state_sha256=_REGISTRATION_DIGEST,
                    target_snapshot_sha256=_TARGET_DIGEST,
                    media_inventory_sha256=_MEDIA_DIGEST,
                    referenced_media_count=2,
                    retrievable_media_count=2,
                    result_json=_result_json(),
                )
                completed_job = (
                    unit_of_work.sync_queue.complete_server_download_recovery(claimed)
                )

        self.assertEqual(completed.phase, ServerDownloadRecoveryPhase.COMPLETED)
        self.assertEqual(completed_job.status, "succeeded")
        self.assertNotIn("media_sync_job_id", completed.result_json)

    def test_active_running_work_still_blocks_authorization(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users, app_user_id, account, _target = _prepared_user(
                Path(temp_dir) / "profiles.sqlite3"
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            queue.enqueue(app_user_id=app_user_id)
            self.assertIsNotNone(queue.claim_next())
            owner = "maintenance:profile_recovery:operation-conflict"
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="maintenance",
                    sync_status=owner,
                )
            )

            with self.assertRaisesRegex(AnkiUserSyncLeaseLostError, "conflicting"):
                queue.authorize_server_download_recovery(
                    app_user_id=app_user_id,
                    operation_id="operation-conflict",
                    maintenance_owner=owner,
                )

    def test_identifier_set_digest_is_order_independent(self) -> None:
        self.assertEqual(
            ordered_identifier_set_sha256(("mutation-b", "mutation-a")),
            ordered_identifier_set_sha256(("mutation-a", "mutation-b")),
        )


def _prepared_user(
    path: Path,
) -> tuple[CanonicalUserAdapters, int, AnkiAccount, StudyTarget]:
    users = canonical_user_adapters(path)
    users.runtimes.upsert_runtime(
        AnkiRuntime(
            runtime_id="recovery-destination",
            display_name="Dedicated Recovery",
            anki_connect_url="http://recovery-anki.example:8765",
            enabled=True,
            created_at="",
            updated_at="",
        )
    )
    app_user_id, account, target = _add_prepared_user(
        users,
        discord_user_id=_DISCORD_USER_ID,
        suffix="recovery",
    )
    return users, app_user_id, account, target


def _add_prepared_user(
    users: CanonicalUserAdapters,
    *,
    discord_user_id: int,
    suffix: str,
) -> tuple[int, AnkiAccount, StudyTarget]:
    app_user = users.identities.ensure_user_for_identity(
        "discord", str(discord_user_id), f"{suffix.title()} User"
    )
    account_id = (
        f"user-{app_user.id}"
        if suffix == "recovery"
        else f"user-{suffix}-{app_user.id}"
    )
    target_id = (
        f"target-{app_user.id}"
        if suffix == "recovery"
        else f"target-{suffix}-{app_user.id}"
    )
    account = users.accounts.upsert_account(
        AnkiAccount(
            account_id=account_id,
            app_user_id=app_user.id,
            display_label=f"{suffix.title()} User",
            anki_runtime_id="primary",
            anki_profile_name=f"AnkiBuilderUser-{discord_user_id}",
            registration_status="registered",
            sync_status="idle",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json='{"syncKey":"persisted-key"}',
            created_at="",
            updated_at="",
        )
    )
    target = users.targets.upsert_target(
        StudyTarget(
            target_id=target_id,
            app_user_id=app_user.id,
            anki_account_id=account.account_id,
            display_name="Chinese Target",
            source_language="zh",
            target_language="en",
            language_pack_id="chinese",
            card_template_id="standard",
            deck_name="Chinese",
            lookup_deck_name="Chinese",
            model_name="Chinese",
            enabled=True,
            default_for_language=True,
            guild_id=None,
            channel_id=None,
            created_at="",
            updated_at="",
        )
    )
    users.targets.select_target(app_user.id, target.target_id)
    return app_user.id, account, target


def _authorize(
    users: CanonicalUserAdapters,
    app_user_id: int,
    account: AnkiAccount,
    target: StudyTarget,
    *,
    discord_user_id: int = _DISCORD_USER_ID,
    operation_id: str = "operation-lifecycle",
) -> ServerDownloadRecoveryRecord:
    owner = f"maintenance:profile_recovery:{operation_id}"
    with users.unit_of_work.open() as unit_of_work:
        unit_of_work.accounts.upsert_account(
            replace(account, registration_status="maintenance", sync_status=owner)
        )
        job = unit_of_work.sync_queue.authorize_server_download_recovery(
            app_user_id=app_user_id,
            operation_id=operation_id,
            maintenance_owner=owner,
        )
        return unit_of_work.server_download_recoveries.create(
            ServerDownloadRecoveryRecord(
                sync_job_id=job.id,
                app_user_id=app_user_id,
                operation_id=operation_id,
                discord_user_id=discord_user_id,
                maintenance_owner=owner,
                account_id=account.account_id,
                source_runtime_id=account.anki_runtime_id,
                destination_runtime_id="recovery-destination",
                destination_pvc_name=_DESTINATION_PVC,
                profile_name=account.anki_profile_name,
                target_id=target.target_id,
                deck_name=target.deck_name,
                model_name=target.model_name,
                source_inventory_sha256=_SOURCE_INVENTORY_DIGEST,
                registration_state_sha256=_REGISTRATION_DIGEST,
                target_snapshot_sha256=_TARGET_DIGEST,
                authorization_sha256=_AUTHORIZATION_DIGEST,
                expected_local_note_count=2,
                minimum_authoritative_card_count=1,
                phase=ServerDownloadRecoveryPhase.AUTHORIZED,
            )
        )


def _advance_to_media(
    users: CanonicalUserAdapters,
    recovery: ServerDownloadRecoveryRecord,
    claimed,
) -> ServerDownloadRecoveryRecord:
    with users.unit_of_work.open() as unit_of_work:
        prepared = unit_of_work.server_download_recoveries.mark_destination_prepared(
            recovery,
            lease_token=claimed.lease_token,
            registration_state_sha256=_REGISTRATION_DIGEST,
            target_snapshot_sha256=_TARGET_DIGEST,
        )
        downloaded = unit_of_work.server_download_recoveries.mark_collection_downloaded(
            prepared,
            lease_token=claimed.lease_token,
            registration_state_sha256=_REGISTRATION_DIGEST,
            target_snapshot_sha256=_TARGET_DIGEST,
            collection_inventory_sha256=_COLLECTION_DIGEST,
            collection_note_count=2,
            collection_card_count=3,
            target_card_count=3,
        )
        return unit_of_work.server_download_recoveries.mark_media_pending(
            downloaded,
            lease_token=claimed.lease_token,
            registration_state_sha256=_REGISTRATION_DIGEST,
            target_snapshot_sha256=_TARGET_DIGEST,
        )


def _result_json() -> str:
    return json.dumps(
        {
            "collection_card_count": 3,
            "collection_inventory_sha256": _COLLECTION_DIGEST,
            "collection_note_count": 2,
            "destination_runtime_id": "recovery-destination",
            "discarded_auto_split_mutation_count": 0,
            "discarded_auto_split_mutation_ids_sha256": (
                ordered_identifier_set_sha256(())
            ),
            "discarded_mutation_count": 0,
            "discarded_mutation_ids_sha256": ordered_identifier_set_sha256(()),
            "media_inventory_sha256": _MEDIA_DIGEST,
            "referenced_media_count": 2,
            "retrievable_media_count": 2,
            "schema_version": 2,
            "superseded_sync_job_count": 0,
            "target_card_count": 3,
        },
        separators=(",", ":"),
        sort_keys=True,
    )


if __name__ == "__main__":
    unittest.main()
