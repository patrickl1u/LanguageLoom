"""SQLite persistence for exact server-authoritative recovery receipts."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Protocol, TypedDict, cast

from anki_builder_app.anki_runtime.models import (
    AnkiRecoveryDestinationAuthorization,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identities import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.server_download_recovery_schema import (
    SERVER_DOWNLOAD_RECOVERY_TABLE,
)
from anki_builder_app.users.sqlite_base import SqliteRepository

from .models import (
    SERVER_DOWNLOAD_RECOVERY_MAINTENANCE_PREFIX,
    SERVER_DOWNLOAD_RECOVERY_MAX_COUNT,
    AnkiUserSyncLeaseLostError,
    ServerDownloadRecoveryPhase,
    ServerDownloadRecoveryRecord,
)

_RECOVERY_KIND = "server_download_recovery"
_LEASE_EXPIRED_ERROR = "server-download recovery operator lease expired"
_DESTINATION_RESERVED_ERROR = (
    "server-download recovery destination is reserved by another active recovery"
)
_DESTINATION_RESERVATION_COLUMNS = frozenset(
    {
        f"{SERVER_DOWNLOAD_RECOVERY_TABLE}.destination_runtime_id",
        f"{SERVER_DOWNLOAD_RECOVERY_TABLE}.destination_pvc_name",
    }
)


class _RecoveryResult(TypedDict):
    discarded_auto_split_mutation_ids_sha256: str
    discarded_auto_split_mutation_count: int
    discarded_mutation_ids_sha256: str
    discarded_mutation_count: int
    collection_card_count: int
    collection_inventory_sha256: str
    collection_note_count: int
    destination_runtime_id: str
    media_inventory_sha256: str
    referenced_media_count: int
    retrievable_media_count: int
    schema_version: int
    superseded_sync_job_count: int
    target_card_count: int


class ServerDownloadRecoveryStore(Protocol):
    """Durable receipt operations used by authorization and execution."""

    def create(
        self,
        recovery: ServerDownloadRecoveryRecord,
    ) -> ServerDownloadRecoveryRecord: ...

    def active_for_user(
        self,
        app_user_id: int,
    ) -> ServerDownloadRecoveryRecord | None: ...

    def active_for_destination(
        self,
        *,
        destination_runtime_id: str,
        destination_pvc_name: str,
    ) -> ServerDownloadRecoveryRecord | None: ...

    def active_destination_authorization(
        self,
        app_user_id: int,
    ) -> AnkiRecoveryDestinationAuthorization | None: ...

    def recovery_for_job(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> ServerDownloadRecoveryRecord | None: ...

    def resume(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        authorization_sha256: str,
    ) -> ServerDownloadRecoveryRecord: ...

    def mark_destination_prepared(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
    ) -> ServerDownloadRecoveryRecord: ...

    def mark_collection_downloaded(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        collection_inventory_sha256: str,
        collection_note_count: int,
        collection_card_count: int,
        target_card_count: int,
    ) -> ServerDownloadRecoveryRecord: ...

    def mark_media_pending(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
    ) -> ServerDownloadRecoveryRecord: ...

    def complete(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        media_inventory_sha256: str,
        referenced_media_count: int,
        retrievable_media_count: int,
        result_json: str,
    ) -> ServerDownloadRecoveryRecord: ...

    def record_failure(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        error_code: str,
        error_type: str,
    ) -> ServerDownloadRecoveryRecord: ...


class SqliteServerDownloadRecoveryStore(SqliteRepository):
    """Persist recovery identity and phase beside its exact queue job."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        super().__init__(database, connection)

    def create(
        self,
        recovery: ServerDownloadRecoveryRecord,
    ) -> ServerDownloadRecoveryRecord:
        """Create an authorization only after its exact fenced job exists."""

        _validate_recovery(recovery)
        if recovery.phase is not ServerDownloadRecoveryPhase.AUTHORIZED:
            raise ValueError("new server-download recovery must be authorized")
        if (
            recovery.result_json
            or recovery.last_error_code
            or recovery.last_error_type
            or recovery.created_at
            or recovery.destination_prepared_at
            or recovery.collection_downloaded_at
            or recovery.media_pending_at
            or recovery.completed_at
            or recovery.updated_at
        ):
            raise ValueError("new server-download recovery has persisted state")
        with self.connection() as connection:
            self._require_authorization_context(connection, recovery)
            try:
                connection.execute(
                    f"""
                    INSERT INTO {SERVER_DOWNLOAD_RECOVERY_TABLE} (
                        sync_job_id,
                        schema_version,
                        app_user_id,
                        operation_id,
                        discord_user_id,
                        maintenance_owner,
                        account_id,
                        source_runtime_id,
                        destination_runtime_id,
                        destination_pvc_name,
                        profile_name,
                        target_id,
                        deck_name,
                        model_name,
                        source_inventory_sha256,
                        registration_state_sha256,
                        target_snapshot_sha256,
                        authorization_sha256,
                        expected_local_note_count,
                        minimum_authoritative_card_count,
                        phase,
                        result_json,
                        last_error_code,
                        last_error_type
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '')
                    """,
                    (
                        recovery.sync_job_id,
                        recovery.schema_version,
                        recovery.app_user_id,
                        recovery.operation_id,
                        str(recovery.discord_user_id),
                        recovery.maintenance_owner,
                        recovery.account_id,
                        recovery.source_runtime_id,
                        recovery.destination_runtime_id,
                        recovery.destination_pvc_name,
                        recovery.profile_name,
                        recovery.target_id,
                        recovery.deck_name,
                        recovery.model_name,
                        recovery.source_inventory_sha256,
                        recovery.registration_state_sha256,
                        recovery.target_snapshot_sha256,
                        recovery.authorization_sha256,
                        recovery.expected_local_note_count,
                        recovery.minimum_authoritative_card_count,
                        recovery.phase.value,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if _is_destination_reservation_conflict(exc):
                    raise AnkiUserSyncLeaseLostError(
                        _DESTINATION_RESERVED_ERROR
                    ) from exc
                raise
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("server-download authorization was not persisted")
        return _recovery_from_row(row)

    def active_for_user(
        self,
        app_user_id: int,
    ) -> ServerDownloadRecoveryRecord | None:
        with self.connection() as connection:
            row = connection.execute(
                f"""
                SELECT *
                FROM {SERVER_DOWNLOAD_RECOVERY_TABLE}
                WHERE app_user_id = ? AND phase <> 'completed'
                ORDER BY created_at DESC, sync_job_id DESC
                LIMIT 1
                """,
                (int(app_user_id),),
            ).fetchone()
        return None if row is None else _recovery_from_row(row)

    def active_for_destination(
        self,
        *,
        destination_runtime_id: str,
        destination_pvc_name: str,
    ) -> ServerDownloadRecoveryRecord | None:
        """Return the sole active receipt reserving either destination key."""

        runtime_id = _validated_destination_key(
            destination_runtime_id,
            label="runtime id",
        )
        pvc_name = _validated_destination_key(
            destination_pvc_name,
            label="PVC name",
        )
        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM {SERVER_DOWNLOAD_RECOVERY_TABLE}
                WHERE phase <> 'completed'
                  AND (
                    destination_runtime_id = ?
                    OR destination_pvc_name = ?
                  )
                ORDER BY created_at, sync_job_id
                LIMIT 2
                """,
                (runtime_id, pvc_name),
            ).fetchall()
        if len(rows) > 1:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery destination reservation is ambiguous"
            )
        return None if not rows else _recovery_from_row(rows[0])

    def active_destination_authorization(
        self,
        app_user_id: int,
    ) -> AnkiRecoveryDestinationAuthorization | None:
        """Project one active receipt into the gateway's narrow authority."""

        recovery = self.active_for_user(app_user_id)
        if recovery is None:
            return None
        return AnkiRecoveryDestinationAuthorization(
            schema_version=recovery.schema_version,
            app_user_id=recovery.app_user_id,
            operation_id=recovery.operation_id,
            maintenance_owner=recovery.maintenance_owner,
            account_id=recovery.account_id,
            source_runtime_id=recovery.source_runtime_id,
            destination_runtime_id=recovery.destination_runtime_id,
            profile_name=recovery.profile_name,
            target_id=recovery.target_id,
            phase=recovery.phase.value,
        )

    def recovery_for_job(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> ServerDownloadRecoveryRecord | None:
        with self.connection() as connection:
            row = self._row_for_job(
                connection,
                sync_job_id,
                app_user_id=int(app_user_id),
            )
        return None if row is None else _recovery_from_row(row)

    def resume(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        authorization_sha256: str,
    ) -> ServerDownloadRecoveryRecord:
        """Requeue the same receipt after revalidating every authorization input."""

        _validate_digest(authorization_sha256)
        if authorization_sha256 != recovery.authorization_sha256:
            raise PermissionError("server-download recovery authorization changed")
        now = _utc_now()
        with self.connection() as connection:
            persisted = self._require_current_context(
                connection,
                recovery,
                registration_state_sha256=registration_state_sha256,
                target_snapshot_sha256=target_snapshot_sha256,
            )
            if persisted.phase is ServerDownloadRecoveryPhase.COMPLETED:
                return persisted
            row = connection.execute(
                """
                SELECT *
                FROM anki_user_sync_queue
                WHERE id = ? AND app_user_id = ?
                """,
                (recovery.sync_job_id, recovery.app_user_id),
            ).fetchone()
            if row is None or str(row["work_kind"]) != _RECOVERY_KIND:
                raise RuntimeError("server-download recovery job identity changed")
            status = str(row["status"])
            if status == "running" and str(row["lease_expires_at"]) > now:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery is already running"
                )
            if status == "running":
                cursor = connection.execute(
                    """
                    UPDATE anki_user_sync_queue
                    SET status = 'failed',
                        error_text = ?,
                        finished_at = ?,
                        not_before_at = '',
                        lease_token = '',
                        lease_expires_at = '',
                        updated_at = ?
                    WHERE id = ?
                      AND app_user_id = ?
                      AND work_kind = ?
                      AND status = 'running'
                      AND (lease_expires_at = '' OR lease_expires_at <= ?)
                    """,
                    (
                        _LEASE_EXPIRED_ERROR,
                        now,
                        now,
                        recovery.sync_job_id,
                        recovery.app_user_id,
                        _RECOVERY_KIND,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        "server-download recovery lease changed while resuming"
                    )
                status = "failed"
            if status not in {"pending", "failed"}:
                raise RuntimeError(
                    f"server-download recovery job cannot resume from {status}"
                )
            self._require_no_conflicting_work(
                connection,
                app_user_id=recovery.app_user_id,
                recovery_job_id=recovery.sync_job_id,
            )
            cursor = connection.execute(
                """
                UPDATE anki_user_sync_queue
                SET status = 'pending',
                    max_attempts = MAX(max_attempts, attempts + 3),
                    error_text = '',
                    not_before_at = '',
                    finished_at = '',
                    lease_token = '',
                    lease_expires_at = '',
                    updated_at = ?
                WHERE id = ?
                  AND app_user_id = ?
                  AND work_kind = ?
                  AND status IN ('pending', 'failed')
                """,
                (
                    now,
                    recovery.sync_job_id,
                    recovery.app_user_id,
                    _RECOVERY_KIND,
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery changed while resuming"
                )
            receipt = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if receipt is None:
            raise RuntimeError("resumed server-download recovery disappeared")
        return _recovery_from_row(receipt)

    def mark_destination_prepared(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
    ) -> ServerDownloadRecoveryRecord:
        """Record that only the dedicated writable destination is loaded."""

        now = _utc_now()
        with self.connection() as connection:
            self._require_current_context(
                connection,
                recovery,
                registration_state_sha256=registration_state_sha256,
                target_snapshot_sha256=target_snapshot_sha256,
            )
            self._require_owned_job(
                connection,
                recovery,
                lease_token=lease_token,
                now=now,
            )
            cursor = connection.execute(
                f"""
                UPDATE {SERVER_DOWNLOAD_RECOVERY_TABLE}
                SET phase = 'destination_prepared',
                    destination_prepared_at = CASE
                        WHEN destination_prepared_at = '' THEN ?
                        ELSE destination_prepared_at
                    END,
                    updated_at = ?
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND phase IN ('authorized', 'destination_prepared')
                """,
                (now, now, recovery.sync_job_id, recovery.app_user_id),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery phase changed before destination preparation"
                )
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("server-download recovery receipt disappeared")
        return _recovery_from_row(row)

    def mark_collection_downloaded(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        collection_inventory_sha256: str,
        collection_note_count: int,
        collection_card_count: int,
        target_card_count: int,
    ) -> ServerDownloadRecoveryRecord:
        """Checkpoint a verified collection so retries never redownload it."""

        _validate_digest(collection_inventory_sha256)
        counts = tuple(
            _bounded_count(value)
            for value in (
                collection_note_count,
                collection_card_count,
                target_card_count,
            )
        )
        if counts[2] < recovery.minimum_authoritative_card_count:
            raise ValueError("downloaded collection is below its authorized floor")
        now = _utc_now()
        with self.connection() as connection:
            self._require_current_context(
                connection,
                recovery,
                registration_state_sha256=registration_state_sha256,
                target_snapshot_sha256=target_snapshot_sha256,
            )
            self._require_owned_job(
                connection,
                recovery,
                lease_token=lease_token,
                now=now,
            )
            cursor = connection.execute(
                f"""
                UPDATE {SERVER_DOWNLOAD_RECOVERY_TABLE}
                SET phase = 'collection_downloaded',
                    collection_inventory_sha256 = ?,
                    collection_note_count = ?,
                    collection_card_count = ?,
                    target_card_count = ?,
                    collection_downloaded_at = CASE
                        WHEN collection_downloaded_at = '' THEN ?
                        ELSE collection_downloaded_at
                    END,
                    updated_at = ?
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND phase = 'destination_prepared'
                """,
                (
                    collection_inventory_sha256,
                    counts[0],
                    counts[1],
                    counts[2],
                    now,
                    now,
                    recovery.sync_job_id,
                    recovery.app_user_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery phase changed before collection checkpoint"
                )
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("collection recovery checkpoint disappeared")
        return _recovery_from_row(row)

    def mark_media_pending(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
    ) -> ServerDownloadRecoveryRecord:
        """Enter resumable referenced-media download without changing collection."""

        now = _utc_now()
        with self.connection() as connection:
            self._require_current_context(
                connection,
                recovery,
                registration_state_sha256=registration_state_sha256,
                target_snapshot_sha256=target_snapshot_sha256,
            )
            self._require_owned_job(
                connection,
                recovery,
                lease_token=lease_token,
                now=now,
            )
            cursor = connection.execute(
                f"""
                UPDATE {SERVER_DOWNLOAD_RECOVERY_TABLE}
                SET phase = 'media_pending',
                    media_pending_at = CASE
                        WHEN media_pending_at = '' THEN ?
                        ELSE media_pending_at
                    END,
                    updated_at = ?
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND phase IN ('collection_downloaded', 'media_pending')
                """,
                (now, now, recovery.sync_job_id, recovery.app_user_id),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery phase changed before media sync"
                )
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("media recovery checkpoint disappeared")
        return _recovery_from_row(row)

    def complete(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
        media_inventory_sha256: str,
        referenced_media_count: int,
        retrievable_media_count: int,
        result_json: str,
    ) -> ServerDownloadRecoveryRecord:
        """Persist one bounded, content-free result while its lease is owned."""

        result = _validate_result_json(result_json)
        _validate_digest(media_inventory_sha256)
        referenced_count = _bounded_count(referenced_media_count)
        retrievable_count = _bounded_count(retrievable_media_count)
        if retrievable_count != referenced_count:
            raise ValueError("server-download recovery media audit is incomplete")
        now = _utc_now()
        with self.connection() as connection:
            persisted = self._require_current_context(
                connection,
                recovery,
                registration_state_sha256=registration_state_sha256,
                target_snapshot_sha256=target_snapshot_sha256,
            )
            self._require_owned_job(
                connection,
                recovery,
                lease_token=lease_token,
                now=now,
            )
            if (
                int(result["target_card_count"])
                < persisted.minimum_authoritative_card_count
            ):
                raise ValueError(
                    "server-download recovery result is below its authorized floor"
                )
            if (
                result["collection_inventory_sha256"]
                != persisted.collection_inventory_sha256
                or int(result["collection_note_count"])
                != persisted.collection_note_count
                or int(result["collection_card_count"])
                != persisted.collection_card_count
                or int(result["target_card_count"]) != persisted.target_card_count
                or result["media_inventory_sha256"] != media_inventory_sha256
                or int(result["referenced_media_count"]) != referenced_count
                or int(result["retrievable_media_count"]) != retrievable_count
                or result["destination_runtime_id"] != persisted.destination_runtime_id
            ):
                raise ValueError(
                    "server-download recovery result does not match its audits"
                )
            cursor = connection.execute(
                f"""
                UPDATE {SERVER_DOWNLOAD_RECOVERY_TABLE}
                SET phase = 'completed',
                    media_inventory_sha256 = ?,
                    referenced_media_count = ?,
                    retrievable_media_count = ?,
                    result_json = ?,
                    last_error_code = '',
                    last_error_type = '',
                    completed_at = ?,
                    updated_at = ?
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND phase = 'media_pending'
                """,
                (
                    media_inventory_sha256,
                    referenced_count,
                    retrievable_count,
                    result_json,
                    now,
                    now,
                    recovery.sync_job_id,
                    recovery.app_user_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery phase changed before completion"
                )
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("completed server-download recovery disappeared")
        return _recovery_from_row(row)

    def record_failure(
        self,
        recovery: ServerDownloadRecoveryRecord,
        *,
        error_code: str,
        error_type: str,
    ) -> ServerDownloadRecoveryRecord:
        """Record only a typed, content-free failure on an active receipt."""

        cleaned_code = error_code.strip()
        cleaned_type = error_type.strip()
        if len(cleaned_code) > 128 or not cleaned_type or len(cleaned_type) > 256:
            raise ValueError("server-download recovery failure type is invalid")
        now = _utc_now()
        with self.connection() as connection:
            persisted = self._require_persisted_identity(connection, recovery)
            if persisted.phase is ServerDownloadRecoveryPhase.COMPLETED:
                return persisted
            cursor = connection.execute(
                f"""
                UPDATE {SERVER_DOWNLOAD_RECOVERY_TABLE}
                SET last_error_code = ?,
                    last_error_type = ?,
                    updated_at = ?
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND phase IN (
                      'authorized', 'destination_prepared',
                      'collection_downloaded', 'media_pending'
                  )
                """,
                (
                    cleaned_code,
                    cleaned_type,
                    now,
                    recovery.sync_job_id,
                    recovery.app_user_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    "server-download recovery phase changed before failure recording"
                )
            row = self._row_for_job(
                connection,
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
            self.commit(connection)
        if row is None:
            raise RuntimeError("failed server-download recovery disappeared")
        return _recovery_from_row(row)

    @staticmethod
    def _row_for_job(
        connection: sqlite3.Connection,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> sqlite3.Row | None:
        return connection.execute(
            f"""
            SELECT *
            FROM {SERVER_DOWNLOAD_RECOVERY_TABLE}
            WHERE sync_job_id = ? AND app_user_id = ?
            """,
            (sync_job_id.strip(), int(app_user_id)),
        ).fetchone()

    @classmethod
    def _require_authorization_context(
        cls,
        connection: sqlite3.Connection,
        recovery: ServerDownloadRecoveryRecord,
    ) -> None:
        job = connection.execute(
            """
            SELECT 1
            FROM anki_user_sync_queue
            WHERE id = ?
              AND app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
            """,
            (recovery.sync_job_id, recovery.app_user_id, _RECOVERY_KIND),
        ).fetchone()
        if job is None:
            raise ValueError(
                "server-download authorization requires its exact pending job"
            )
        cls._require_account_target_ownership(connection, recovery)

    @classmethod
    def _require_current_context(
        cls,
        connection: sqlite3.Connection,
        recovery: ServerDownloadRecoveryRecord,
        *,
        registration_state_sha256: str,
        target_snapshot_sha256: str,
    ) -> ServerDownloadRecoveryRecord:
        _validate_digest(registration_state_sha256)
        _validate_digest(target_snapshot_sha256)
        persisted = cls._require_persisted_identity(connection, recovery)
        if registration_state_sha256 != persisted.registration_state_sha256:
            raise PermissionError("server-download registration state changed")
        if target_snapshot_sha256 != persisted.target_snapshot_sha256:
            raise PermissionError("server-download target snapshot changed")
        cls._require_account_target_ownership(connection, persisted)
        return persisted

    @classmethod
    def _require_persisted_identity(
        cls,
        connection: sqlite3.Connection,
        recovery: ServerDownloadRecoveryRecord,
    ) -> ServerDownloadRecoveryRecord:
        _validate_recovery(recovery)
        row = cls._row_for_job(
            connection,
            recovery.sync_job_id,
            app_user_id=recovery.app_user_id,
        )
        if row is None:
            raise LookupError("server-download recovery receipt is missing")
        persisted = _recovery_from_row(row)
        if _recovery_identity(persisted) != _recovery_identity(recovery):
            raise PermissionError("server-download recovery identity changed")
        return persisted

    @staticmethod
    def _require_account_target_ownership(
        connection: sqlite3.Connection,
        recovery: ServerDownloadRecoveryRecord,
    ) -> None:
        account = connection.execute(
            """
            SELECT 1
            FROM anki_accounts
            WHERE account_id = ?
              AND app_user_id = ?
              AND anki_runtime_id = ?
              AND anki_profile_name = ?
              AND registration_status = 'maintenance'
              AND sync_status = ?
            """,
            (
                recovery.account_id,
                recovery.app_user_id,
                recovery.source_runtime_id,
                recovery.profile_name,
                recovery.maintenance_owner,
            ),
        ).fetchone()
        if account is None:
            raise PermissionError(
                "server-download recovery maintenance fence is not owned"
            )
        identity = connection.execute(
            """
            SELECT 1
            FROM external_identities
            WHERE app_user_id = ?
              AND provider = ?
              AND provider_subject = ?
            """,
            (
                recovery.app_user_id,
                DISCORD_IDENTITY_PROVIDER,
                str(recovery.discord_user_id),
            ),
        ).fetchone()
        if identity is None:
            raise PermissionError("server-download Discord identity changed")
        target = connection.execute(
            """
            SELECT 1
            FROM study_targets AS target
            JOIN study_target_selections AS selection
              ON selection.app_user_id = target.app_user_id
             AND selection.target_id = target.target_id
            WHERE target.target_id = ?
              AND target.app_user_id = ?
              AND target.anki_account_id = ?
              AND target.deck_name = ?
              AND target.model_name = ?
              AND target.enabled = 1
            """,
            (
                recovery.target_id,
                recovery.app_user_id,
                recovery.account_id,
                recovery.deck_name,
                recovery.model_name,
            ),
        ).fetchone()
        if target is None:
            raise PermissionError("server-download target ownership changed")

    @staticmethod
    def _require_owned_job(
        connection: sqlite3.Connection,
        recovery: ServerDownloadRecoveryRecord,
        *,
        lease_token: str,
        now: str,
    ) -> None:
        cleaned_lease = lease_token.strip()
        if not cleaned_lease:
            raise ValueError("server-download recovery lease token is required")
        row = connection.execute(
            """
            SELECT 1
            FROM anki_user_sync_queue
            WHERE id = ?
              AND app_user_id = ?
              AND work_kind = ?
              AND status = 'running'
              AND lease_token = ?
              AND lease_expires_at > ?
            """,
            (
                recovery.sync_job_id,
                recovery.app_user_id,
                _RECOVERY_KIND,
                cleaned_lease,
                now,
            ),
        ).fetchone()
        if row is None:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery lease is no longer owned"
            )

    @staticmethod
    def _require_no_conflicting_work(
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        recovery_job_id: str,
    ) -> None:
        conflict = connection.execute(
            """
            SELECT work_kind, status
            FROM anki_user_sync_queue
            WHERE app_user_id = ?
              AND id <> ?
              AND (
                  status = 'running'
                  OR (
                      work_kind = 'server_download_recovery'
                      AND status = 'pending'
                  )
              )
            ORDER BY created_at, id
            LIMIT 1
            """,
            (app_user_id, recovery_job_id),
        ).fetchone()
        if conflict is not None:
            raise AnkiUserSyncLeaseLostError(
                "conflicting Anki synchronization work is active"
            )


def _recovery_from_row(row: sqlite3.Row) -> ServerDownloadRecoveryRecord:
    return ServerDownloadRecoveryRecord(
        sync_job_id=str(row["sync_job_id"]),
        app_user_id=int(row["app_user_id"]),
        operation_id=str(row["operation_id"]),
        discord_user_id=int(str(row["discord_user_id"])),
        maintenance_owner=str(row["maintenance_owner"]),
        account_id=str(row["account_id"]),
        source_runtime_id=str(row["source_runtime_id"]),
        destination_runtime_id=str(row["destination_runtime_id"]),
        destination_pvc_name=str(row["destination_pvc_name"]),
        profile_name=str(row["profile_name"]),
        target_id=str(row["target_id"]),
        deck_name=str(row["deck_name"]),
        model_name=str(row["model_name"]),
        source_inventory_sha256=str(row["source_inventory_sha256"]),
        registration_state_sha256=str(row["registration_state_sha256"]),
        target_snapshot_sha256=str(row["target_snapshot_sha256"]),
        authorization_sha256=str(row["authorization_sha256"]),
        expected_local_note_count=int(row["expected_local_note_count"]),
        minimum_authoritative_card_count=int(row["minimum_authoritative_card_count"]),
        phase=ServerDownloadRecoveryPhase(str(row["phase"])),
        schema_version=int(row["schema_version"]),
        collection_inventory_sha256=str(row["collection_inventory_sha256"]),
        collection_note_count=int(row["collection_note_count"]),
        collection_card_count=int(row["collection_card_count"]),
        target_card_count=int(row["target_card_count"]),
        media_inventory_sha256=str(row["media_inventory_sha256"]),
        referenced_media_count=int(row["referenced_media_count"]),
        retrievable_media_count=int(row["retrievable_media_count"]),
        result_json=str(row["result_json"]),
        last_error_code=str(row["last_error_code"]),
        last_error_type=str(row["last_error_type"]),
        created_at=str(row["created_at"]),
        destination_prepared_at=str(row["destination_prepared_at"]),
        collection_downloaded_at=str(row["collection_downloaded_at"]),
        media_pending_at=str(row["media_pending_at"]),
        completed_at=str(row["completed_at"]),
        updated_at=str(row["updated_at"]),
    )


def _validate_recovery(recovery: ServerDownloadRecoveryRecord) -> None:
    text_values = (
        recovery.sync_job_id,
        recovery.operation_id,
        recovery.maintenance_owner,
        recovery.account_id,
        recovery.source_runtime_id,
        recovery.destination_runtime_id,
        recovery.destination_pvc_name,
        recovery.profile_name,
        recovery.target_id,
        recovery.deck_name,
        recovery.model_name,
    )
    if any(not value.strip() or value != value.strip() for value in text_values):
        raise ValueError("server-download recovery identity is incomplete")
    expected_owner = SERVER_DOWNLOAD_RECOVERY_MAINTENANCE_PREFIX + recovery.operation_id
    if recovery.maintenance_owner != expected_owner:
        raise ValueError("server-download recovery maintenance owner is invalid")
    if recovery.app_user_id <= 0 or recovery.discord_user_id <= 0:
        raise ValueError("server-download recovery owner is invalid")
    if recovery.schema_version not in {1, 2}:
        raise ValueError("server-download recovery version is invalid")
    if (
        recovery.schema_version == 1
        and recovery.phase is not ServerDownloadRecoveryPhase.COMPLETED
    ):
        raise ValueError("legacy server-download recovery is not completed")
    if (
        recovery.schema_version == 2
        and recovery.destination_runtime_id == recovery.source_runtime_id
    ):
        raise ValueError("server-download recovery destination is invalid")
    if (
        not 0
        <= recovery.expected_local_note_count
        <= SERVER_DOWNLOAD_RECOVERY_MAX_COUNT
    ):
        raise ValueError("server-download expected note count is invalid")
    if (
        not 1
        <= recovery.minimum_authoritative_card_count
        <= SERVER_DOWNLOAD_RECOVERY_MAX_COUNT
    ):
        raise ValueError("server-download authoritative floor is invalid")
    for digest in (
        recovery.source_inventory_sha256,
        recovery.registration_state_sha256,
        recovery.target_snapshot_sha256,
        recovery.authorization_sha256,
    ):
        _validate_digest(digest)


def _validate_result_json(result_json: str) -> _RecoveryResult:
    if len(result_json.encode("utf-8")) > 4096:
        raise ValueError("server-download recovery result is too large")
    try:
        value = json.loads(result_json)
    except json.JSONDecodeError as exc:
        raise ValueError("server-download recovery result is invalid JSON") from exc
    expected_keys = {
        "discarded_auto_split_mutation_ids_sha256",
        "discarded_auto_split_mutation_count",
        "discarded_mutation_ids_sha256",
        "discarded_mutation_count",
        "collection_card_count",
        "collection_inventory_sha256",
        "collection_note_count",
        "destination_runtime_id",
        "media_inventory_sha256",
        "referenced_media_count",
        "retrievable_media_count",
        "schema_version",
        "superseded_sync_job_count",
        "target_card_count",
    }
    if not isinstance(value, dict) or set(value) != expected_keys:
        raise ValueError("server-download recovery result shape is invalid")
    if value["schema_version"] != 2:
        raise ValueError("server-download recovery result version is invalid")
    for key in (
        "discarded_auto_split_mutation_count",
        "discarded_mutation_count",
        "collection_card_count",
        "collection_note_count",
        "referenced_media_count",
        "retrievable_media_count",
        "superseded_sync_job_count",
        "target_card_count",
    ):
        item = value[key]
        if (
            not isinstance(item, int)
            or isinstance(item, bool)
            or not 0 <= item <= SERVER_DOWNLOAD_RECOVERY_MAX_COUNT
        ):
            raise ValueError("server-download recovery result count is invalid")
    for key in (
        "collection_inventory_sha256",
        "media_inventory_sha256",
        "discarded_mutation_ids_sha256",
        "discarded_auto_split_mutation_ids_sha256",
    ):
        digest = value[key]
        if not isinstance(digest, str):
            raise ValueError("server-download recovery result digest is invalid")
        _validate_digest(digest)
    return cast(_RecoveryResult, value)


def _validate_digest(digest: str) -> None:
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError("server-download recovery digest is invalid")


def _validated_destination_key(value: str, *, label: str) -> str:
    cleaned = value.strip()
    if not cleaned or cleaned != value:
        raise ValueError(f"server-download recovery destination {label} is invalid")
    return cleaned


def _is_destination_reservation_conflict(exc: sqlite3.IntegrityError) -> bool:
    prefix = "UNIQUE constraint failed: "
    message = str(exc)
    if not message.startswith(prefix):
        return False
    columns = frozenset(part.strip() for part in message[len(prefix) :].split(","))
    return columns in (
        frozenset({column}) for column in _DESTINATION_RESERVATION_COLUMNS
    )


def _bounded_count(value: int) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 0 <= value <= SERVER_DOWNLOAD_RECOVERY_MAX_COUNT
    ):
        raise ValueError("server-download recovery count is invalid")
    return value


def _recovery_identity(recovery: ServerDownloadRecoveryRecord) -> tuple[object, ...]:
    return (
        recovery.sync_job_id,
        recovery.app_user_id,
        recovery.operation_id,
        recovery.discord_user_id,
        recovery.maintenance_owner,
        recovery.account_id,
        recovery.source_runtime_id,
        recovery.destination_runtime_id,
        recovery.destination_pvc_name,
        recovery.profile_name,
        recovery.target_id,
        recovery.deck_name,
        recovery.model_name,
        recovery.source_inventory_sha256,
        recovery.registration_state_sha256,
        recovery.target_snapshot_sha256,
        recovery.authorization_sha256,
        recovery.expected_local_note_count,
        recovery.minimum_authoritative_card_count,
    )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
