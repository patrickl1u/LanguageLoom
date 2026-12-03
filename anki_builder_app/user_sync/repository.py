"""SQLite persistence for queued user-level synchronization."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import UTC, datetime, timedelta

from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
    parse_mutation_postcondition,
)
from anki_builder_app.users.sqlite_base import SqliteRepository
from anki_builder_app.users.sync_queue_leases import LEASE_EXPIRED_ERROR

from .models import (
    MEDIA_SYNC_RESUME_DELAY_SECONDS,
    SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS,
    SERVER_DOWNLOAD_RECOVERY_MAINTENANCE_PREFIX,
    AnkiUserSyncLeaseLostError,
    AnkiUserSyncQueueJob,
    AnkiUserSyncFailure,
    AnkiUserSyncWorkKind,
    AnkiUserSyncWaitReason,
    MutationRecoveryReconciliation,
    MutationRecoveryReconciliationState,
    PendingCancellation,
    PendingCancellationState,
    SYNC_QUEUE_LEASE_SECONDS,
    SYNC_QUEUE_RETRY_BASE_DELAY_SECONDS,
    SYNC_QUEUE_RETRY_MAX_DELAY_SECONDS,
    SYNC_QUEUE_WAIT_RETRY_SECONDS,
)

SYNC_QUEUE_TABLE = "anki_user_sync_queue"
_LEASE_EXPIRED_ERROR_CODE = "worker_lease_expired"
_LEASE_EXPIRED_ERROR_TYPE = "AnkiUserSyncLeaseLostError"
_UNRESOLVED_MUTATION_ERROR = (
    "an interrupted Anki mutation must be inspected before synchronization"
)
_SERVER_DOWNLOAD_RECOVERY_SUPERSEDED_ERROR = (
    "superseded by server-download recovery {job_id}"
)
_WAIT_MESSAGES = {
    AnkiUserSyncWaitReason.RUNTIME_BUSY: (
        "Waiting for the Anki runtime; synchronization has not started."
    ),
    AnkiUserSyncWaitReason.MUTATION_RECOVERY_PENDING: (
        "Waiting for prior Anki changes to be verified; synchronization has not started."
    ),
}


class SqliteAnkiUserSyncQueueRepository(SqliteRepository):
    """Persist sync jobs owned by canonical application users."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        super().__init__(database, connection)

    def enqueue(
        self,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
        work_kind: AnkiUserSyncWorkKind = AnkiUserSyncWorkKind.ACCOUNT,
        delay_seconds: int = 0,
        require_registered: bool = False,
    ) -> AnkiUserSyncQueueJob:
        """Queue work, optionally requiring registration in the same transaction."""

        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            if require_registered:
                self._require_registered_account(
                    connection,
                    app_user_id=int(app_user_id),
                )
            job = self.enqueue_in_transaction(
                connection,
                app_user_id=app_user_id,
                profile_count=profile_count,
                max_attempts=max_attempts,
                work_kind=work_kind,
                delay_seconds=delay_seconds,
            )
            self._update_account_projection(
                connection,
                app_user_id=job.app_user_id,
                completed_kind=job.work_kind,
                queue_status="pending",
                error=job.error_text,
                registration_payload_json=None,
                require_account=False,
                promote_registration=False,
            )
            self.commit(connection)
        return job

    def enqueue_in_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
        work_kind: AnkiUserSyncWorkKind = AnkiUserSyncWorkKind.ACCOUNT,
        delay_seconds: int = 0,
    ) -> AnkiUserSyncQueueJob:
        """Queue a sync job within a caller-owned SQLite transaction."""

        now = _utc_now()
        user_id = int(app_user_id)
        normalized_kind = AnkiUserSyncWorkKind(work_kind)
        if normalized_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery requires operator authorization")
        not_before_at = (
            _utc_after(max(1, int(delay_seconds))) if int(delay_seconds) > 0 else ""
        )
        self._recover_expired_leases(connection, now)
        existing = connection.execute(
            f"""
            SELECT *
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id, normalized_kind.value),
        ).fetchone()
        if existing is not None:
            cursor = connection.execute(
                f"""
                UPDATE {SYNC_QUEUE_TABLE}
                SET profile_count = ?,
                    not_before_at = CASE
                        WHEN ? = '' THEN ''
                        WHEN not_before_at = '' THEN ''
                        WHEN not_before_at <= ? THEN not_before_at
                        ELSE ?
                    END,
                    updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    max(0, int(profile_count)),
                    not_before_at,
                    not_before_at,
                    not_before_at,
                    now,
                    str(existing["id"]),
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    f"pending sync queue job changed during enqueue: {existing['id']}"
                )
            row = connection.execute(
                f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                (str(existing["id"]),),
            ).fetchone()
            return _job_from_row(row)
        job_id = secrets.token_urlsafe(18)
        connection.execute(
            f"""
            INSERT INTO {SYNC_QUEUE_TABLE} (
                id,
                app_user_id,
                status,
                attempts,
                max_attempts,
                profile_count,
                work_kind,
                not_before_at,
                created_at,
                updated_at
            )
            VALUES (?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                user_id,
                max(1, int(max_attempts)),
                max(0, int(profile_count)),
                normalized_kind.value,
                not_before_at,
                now,
                now,
            ),
        )
        row = connection.execute(
            f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
            (job_id,),
        ).fetchone()
        return _job_from_row(row)

    def authorize_server_download_recovery(
        self,
        *,
        app_user_id: int,
        operation_id: str,
        maintenance_owner: str,
        max_attempts: int = 3,
    ) -> AnkiUserSyncQueueJob:
        """Create the destructive work item only for its exact maintenance fence."""

        user_id = int(app_user_id)
        operation = operation_id.strip()
        owner = maintenance_owner.strip()
        if (
            user_id <= 0
            or not operation
            or operation != operation_id
            or owner != SERVER_DOWNLOAD_RECOVERY_MAINTENANCE_PREFIX + operation
            or isinstance(max_attempts, bool)
            or int(max_attempts) <= 0
        ):
            raise ValueError("server-download recovery authorization is invalid")
        now = _utc_now()
        job_id = secrets.token_urlsafe(18)
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._recover_expired_leases(connection, now)
                account = connection.execute(
                    """
                    SELECT 1
                    FROM anki_accounts
                    WHERE app_user_id = ?
                      AND registration_status = 'maintenance'
                      AND sync_status = ?
                    """,
                    (user_id, owner),
                ).fetchone()
                if account is None:
                    raise PermissionError(
                        "server-download recovery maintenance fence is not owned"
                    )
                conflict = connection.execute(
                    f"""
                    SELECT work_kind, status
                    FROM {SYNC_QUEUE_TABLE}
                    WHERE app_user_id = ?
                      AND (
                          status = 'running'
                          OR (
                              status = 'pending'
                              AND work_kind = 'server_download_recovery'
                          )
                      )
                    ORDER BY created_at, id
                    LIMIT 1
                    """,
                    (user_id,),
                ).fetchone()
                if conflict is not None:
                    raise AnkiUserSyncLeaseLostError(
                        "conflicting Anki synchronization work is active"
                    )
                connection.execute(
                    f"""
                    INSERT INTO {SYNC_QUEUE_TABLE} (
                        id,
                        app_user_id,
                        status,
                        attempts,
                        max_attempts,
                        profile_count,
                        work_kind,
                        not_before_at,
                        created_at,
                        updated_at
                    )
                    VALUES (?, ?, 'pending', 0, ?, 1, ?, '', ?, ?)
                    """,
                    (
                        job_id,
                        user_id,
                        int(max_attempts),
                        AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY.value,
                        now,
                        now,
                    ),
                )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job_id,),
                ).fetchone()
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        if row is None:
            raise RuntimeError("server-download recovery job was not persisted")
        return _job_from_row(row)

    def claim_next(
        self,
        *,
        exclude_job_ids: frozenset[str] = frozenset(),
    ) -> AnkiUserSyncQueueJob | None:
        """Claim ordinary pending sync; operator-only recovery is excluded."""

        return self._claim_pending(exclude_job_ids=exclude_job_ids)

    def claim_foreground_media(
        self, sync_job_id: str, *, app_user_id: int
    ) -> AnkiUserSyncQueueJob | None:
        """Claim the exact persisted media handoff before its background delay."""

        return self._claim_pending(foreground_media=(sync_job_id, app_user_id))

    def _claim_pending(
        self,
        *,
        exclude_job_ids: frozenset[str] = frozenset(),
        foreground_media: tuple[str, int] | None = None,
    ) -> AnkiUserSyncQueueJob | None:

        now = _utc_now()
        lease_token = secrets.token_urlsafe(24)
        lease_expires_at = _utc_after(SYNC_QUEUE_LEASE_SECONDS)
        excluded = tuple(sorted(str(job_id) for job_id in exclude_job_ids))
        exclusion_sql = ""
        due_sql = "(candidate.not_before_at = '' OR candidate.not_before_at <= ?)"
        query_parameters: list[object] = [now]
        if foreground_media is not None:
            due_sql = """
                candidate.id = ? AND candidate.app_user_id = ?
                AND candidate.work_kind = 'media'
                AND EXISTS (
                    SELECT 1 FROM anki_accounts AS owner
                    WHERE owner.app_user_id = candidate.app_user_id
                      AND owner.registration_status = 'registered'
                )
                AND EXISTS (
                    SELECT 1 FROM anki_mutation_outcomes AS receipt
                    WHERE receipt.app_user_id = candidate.app_user_id
                      AND receipt.sync_job_id = candidate.id
                      AND receipt.commit_state = 'committed'
                      AND receipt.sync_state = 'media_pending'
                )
            """
            query_parameters = list(foreground_media)
        if excluded:
            placeholders = ", ".join("?" for _job_id in excluded)
            exclusion_sql = f"AND candidate.id NOT IN ({placeholders})"
            query_parameters.extend(excluded)
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            self._recover_expired_leases(connection, now)
            row = connection.execute(
                f"""
                SELECT candidate.*
                FROM {SYNC_QUEUE_TABLE} AS candidate
                WHERE candidate.status = 'pending'
                  AND candidate.work_kind <> 'server_download_recovery'
                  AND candidate.attempts < candidate.max_attempts
                  AND ({due_sql})
                  {exclusion_sql}
                  AND NOT EXISTS (
                      SELECT 1
                      FROM anki_accounts AS maintained_account
                      WHERE maintained_account.app_user_id = candidate.app_user_id
                        AND maintained_account.registration_status = 'maintenance'
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM {SYNC_QUEUE_TABLE} AS active
                      WHERE active.app_user_id = candidate.app_user_id
                        AND active.status = 'running'
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM anki_accounts AS candidate_account
                      JOIN anki_accounts AS active_account
                        ON active_account.anki_runtime_id =
                           candidate_account.anki_runtime_id
                      JOIN {SYNC_QUEUE_TABLE} AS active_runtime_job
                        ON active_runtime_job.app_user_id =
                           active_account.app_user_id
                       AND active_runtime_job.status = 'running'
                      WHERE candidate_account.app_user_id =
                            candidate.app_user_id
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM anki_mutation_outcomes AS intent
                      WHERE intent.app_user_id = candidate.app_user_id
                        AND (
                            (
                                intent.commit_state = 'armed'
                                AND intent.sync_state
                                    <> 'discarded_by_server_recovery'
                            )
                            OR (
                                intent.commit_state = 'committed'
                                AND intent.sync_state = 'blocked'
                            )
                        )
                  )
                ORDER BY
                    CASE
                        WHEN candidate.not_before_at = ''
                        THEN candidate.created_at
                        ELSE candidate.not_before_at
                    END ASC,
                    CASE candidate.work_kind
                        WHEN 'media' THEN 1
                        ELSE 0
                    END ASC,
                    candidate.created_at ASC,
                    candidate.id ASC
                LIMIT 1
                """,
                tuple(query_parameters),
            ).fetchone()
            if row is None:
                self.commit(connection)
                return None
            cursor = connection.execute(
                f"""
                UPDATE {SYNC_QUEUE_TABLE}
                SET status = 'running',
                    attempts = attempts + 1,
                    started_at = ?,
                    updated_at = ?,
                    error_text = '',
                    finished_at = '',
                    lease_token = ?,
                    lease_expires_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    now,
                    now,
                    lease_token,
                    lease_expires_at,
                    str(row["id"]),
                ),
            )
            claimed = connection.execute(
                f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                (str(row["id"]),),
            ).fetchone()
            if cursor.rowcount != 1 or claimed is None:
                if owns_transaction:
                    connection.rollback()
                raise AnkiUserSyncLeaseLostError("sync queue claim was lost")
            self.commit(connection)
        return _job_from_row(claimed)

    def claim_server_download_recovery(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> AnkiUserSyncQueueJob | None:
        """Claim one exact authorized recovery; never consume another user's job."""

        job_id = sync_job_id.strip()
        user_id = int(app_user_id)
        if not job_id or user_id <= 0:
            raise ValueError("exact server-download recovery identity is required")
        now = _utc_now()
        lease_token = secrets.token_urlsafe(24)
        lease_expires_at = _utc_after(SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS)
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._recover_expired_leases(connection, now)
                row = connection.execute(
                    f"""
                    SELECT candidate.*
                    FROM {SYNC_QUEUE_TABLE} AS candidate
                    JOIN anki_server_download_recoveries AS recovery
                      ON recovery.sync_job_id = candidate.id
                     AND recovery.app_user_id = candidate.app_user_id
                    JOIN anki_accounts AS maintained_account
                      ON maintained_account.app_user_id = candidate.app_user_id
                     AND maintained_account.account_id = recovery.account_id
                     AND maintained_account.anki_runtime_id = recovery.source_runtime_id
                     AND maintained_account.anki_profile_name = recovery.profile_name
                    JOIN external_identities AS recovery_identity
                      ON recovery_identity.app_user_id = recovery.app_user_id
                     AND recovery_identity.provider = 'discord'
                     AND recovery_identity.provider_subject = recovery.discord_user_id
                    JOIN study_targets AS recovery_target
                      ON recovery_target.target_id = recovery.target_id
                     AND recovery_target.app_user_id = recovery.app_user_id
                     AND recovery_target.anki_account_id = recovery.account_id
                     AND recovery_target.deck_name = recovery.deck_name
                     AND recovery_target.model_name = recovery.model_name
                     AND recovery_target.enabled = 1
                    JOIN study_target_selections AS recovery_selection
                      ON recovery_selection.app_user_id = recovery.app_user_id
                     AND recovery_selection.target_id = recovery.target_id
                    WHERE candidate.id = ?
                      AND candidate.app_user_id = ?
                      AND candidate.work_kind = 'server_download_recovery'
                      AND candidate.status = 'pending'
                      AND candidate.attempts < candidate.max_attempts
                      AND (
                          candidate.not_before_at = ''
                          OR candidate.not_before_at <= ?
                      )
                      AND recovery.phase IN (
                          'authorized', 'destination_prepared',
                          'collection_downloaded', 'media_pending'
                      )
                      AND maintained_account.registration_status = 'maintenance'
                      AND maintained_account.sync_status = recovery.maintenance_owner
                    """,
                    (job_id, user_id, now),
                ).fetchone()
                if row is None:
                    self.commit(connection)
                    return None
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'running',
                        attempts = attempts + 1,
                        started_at = ?,
                        updated_at = ?,
                        error_text = '',
                        finished_at = '',
                        lease_token = ?,
                        lease_expires_at = ?
                    WHERE id = ?
                      AND app_user_id = ?
                      AND work_kind = 'server_download_recovery'
                      AND status = 'pending'
                    """,
                    (
                        now,
                        now,
                        lease_token,
                        lease_expires_at,
                        job_id,
                        user_id,
                    ),
                )
                claimed = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if cursor.rowcount != 1 or claimed is None:
                    raise AnkiUserSyncLeaseLostError(
                        "exact server-download recovery claim was lost"
                    )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(claimed)

    def complete_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        registration_payload_json: str | None = None,
    ) -> AnkiUserSyncQueueJob:
        """Complete only a recovery whose collection and media audits are durable."""

        self._require_server_download_recovery_job(job)
        if registration_payload_json is not None:
            raise ValueError(
                "server-download completion cannot replace registration state"
            )
        now = _utc_now()
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_server_download_recovery(
                    connection,
                    job,
                    lease_token=job.lease_token,
                    now=now,
                    required_phase="completed",
                )
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'succeeded',
                        error_text = '',
                        updated_at = ?,
                        finished_at = ?,
                        not_before_at = '',
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id = ?
                      AND app_user_id = ?
                      AND work_kind = 'server_download_recovery'
                      AND status = 'running'
                      AND lease_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        now,
                        now,
                        job.id,
                        job.app_user_id,
                        job.lease_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"server-download recovery lease is no longer owned: {job.id}"
                    )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    def supersede_pending_for_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        lease_token: str,
    ) -> tuple[str, ...]:
        """Supersede only this user's pending mutation recovery at cutover."""

        self._require_server_download_recovery_job(job)
        now = _utc_now()
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_server_download_recovery(
                    connection,
                    job,
                    lease_token=lease_token,
                    now=now,
                    required_phase="media_pending",
                )
                rows = connection.execute(
                    f"""
                    SELECT DISTINCT queue.id, queue.created_at
                    FROM {SYNC_QUEUE_TABLE} AS queue
                    LEFT JOIN anki_mutation_outcomes AS outcome
                      ON outcome.sync_job_id = queue.id
                     AND outcome.app_user_id = queue.app_user_id
                    WHERE queue.app_user_id = ?
                      AND queue.id <> ?
                      AND queue.status = 'pending'
                      AND (
                          queue.work_kind = 'mutation_recovery'
                          OR (
                              outcome.commit_state = 'committed'
                              AND outcome.sync_state IN ('pending', 'media_pending')
                          )
                      )
                    ORDER BY queue.created_at, queue.id
                    """,
                    (job.app_user_id, job.id),
                ).fetchall()
                superseded_ids = tuple(str(row["id"]) for row in rows)
                if not superseded_ids:
                    self.commit(connection)
                    return ()
                placeholders = ", ".join("?" for _job_id in superseded_ids)
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'superseded',
                        error_text = ?,
                        updated_at = ?,
                        finished_at = ?,
                        not_before_at = '',
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id IN ({placeholders})
                      AND app_user_id = ?
                      AND status = 'pending'
                      AND (
                          work_kind = 'mutation_recovery'
                          OR EXISTS (
                              SELECT 1
                              FROM anki_mutation_outcomes AS outcome
                              WHERE outcome.sync_job_id = {SYNC_QUEUE_TABLE}.id
                                AND outcome.app_user_id = {SYNC_QUEUE_TABLE}.app_user_id
                                AND outcome.commit_state = 'committed'
                                AND outcome.sync_state IN ('pending', 'media_pending')
                          )
                      )
                    """,
                    (
                        _SERVER_DOWNLOAD_RECOVERY_SUPERSEDED_ERROR.format(
                            job_id=job.id
                        ),
                        now,
                        now,
                        *superseded_ids,
                        job.app_user_id,
                    ),
                )
                if cursor.rowcount != len(superseded_ids):
                    raise AnkiUserSyncLeaseLostError(
                        "pending mutation recovery jobs changed during cutover"
                    )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return superseded_ids

    def fail_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
    ) -> AnkiUserSyncQueueJob:
        """Retry or terminally fail recovery without ordinary sync projections."""

        self._require_server_download_recovery_job(job)
        now = _utc_now()
        queue_status = (
            "failed"
            if not failure.retryable or job.attempts >= job.max_attempts
            else "pending"
        )
        not_before_at = (
            _utc_after(_retry_delay_seconds(job.attempts))
            if queue_status == "pending"
            else ""
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                current = connection.execute(
                    f"""
                    SELECT queue.*, recovery.phase AS recovery_phase
                    FROM {SYNC_QUEUE_TABLE} AS queue
                    LEFT JOIN anki_server_download_recoveries AS recovery
                      ON recovery.sync_job_id = queue.id
                     AND recovery.app_user_id = queue.app_user_id
                    WHERE queue.id = ? AND queue.app_user_id = ?
                    """,
                    (job.id, job.app_user_id),
                ).fetchone()
                if (
                    current is not None
                    and str(current["work_kind"])
                    == AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY.value
                    and str(current["status"]) == "succeeded"
                    and str(current["recovery_phase"]) == "completed"
                ):
                    self.commit(connection)
                    return _job_from_row(current)
                self._require_owned_server_download_recovery_lease(
                    connection,
                    job,
                    lease_token=job.lease_token,
                    now=now,
                )
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = ?,
                        error_text = ?,
                        updated_at = ?,
                        finished_at = CASE WHEN ? = 'failed' THEN ? ELSE '' END,
                        not_before_at = ?,
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id = ?
                      AND app_user_id = ?
                      AND work_kind = 'server_download_recovery'
                      AND status = 'running'
                      AND lease_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        queue_status,
                        failure.message[:2000],
                        now,
                        queue_status,
                        now,
                        not_before_at,
                        job.id,
                        job.app_user_id,
                        job.lease_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"server-download recovery lease is no longer owned: {job.id}"
                    )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    def renew_lease(self, job: AnkiUserSyncQueueJob) -> AnkiUserSyncQueueJob:
        """Extend a running job lease only when this worker still owns it."""

        now = _utc_now()
        lease_expires_at = _utc_after(
            SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS
            if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
            else SYNC_QUEUE_LEASE_SECONDS
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                f"""
                UPDATE {SYNC_QUEUE_TABLE}
                SET updated_at = ?,
                    lease_expires_at = ?
                WHERE id = ?
                  AND app_user_id = ?
                  AND work_kind = ?
                  AND status = 'running'
                  AND lease_token = ?
                  AND lease_expires_at > ?
                """,
                (
                    now,
                    lease_expires_at,
                    job.id,
                    job.app_user_id,
                    job.work_kind.value,
                    job.lease_token,
                    now,
                ),
            )
            row = connection.execute(
                f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                (job.id,),
            ).fetchone()
            if cursor.rowcount != 1 or row is None:
                if owns_transaction:
                    connection.rollback()
                raise AnkiUserSyncLeaseLostError(
                    f"sync queue lease is no longer owned: {job.id}"
                )
            self.commit(connection)
        return _job_from_row(row)

    def complete_success(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        registration_payload_json: str | None,
    ) -> AnkiUserSyncQueueJob:
        """Atomically complete a job and its account sync projection."""

        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery requires specialized completion")
        return self._complete(
            job,
            queue_status="succeeded",
            failure=None,
            registration_payload_json=registration_payload_json,
        )

    def complete_failure(
        self,
        job: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
        *,
        registration_payload_json: str | None = None,
    ) -> AnkiUserSyncQueueJob:
        """Atomically record a retry or terminal failure and account status."""

        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery requires specialized failure")
        queue_status = (
            "failed"
            if not failure.retryable or job.attempts >= job.max_attempts
            else "pending"
        )
        return self._complete(
            job,
            queue_status=queue_status,
            failure=failure,
            registration_payload_json=registration_payload_json,
        )

    def defer_waiting(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        reason: AnkiUserSyncWaitReason,
    ) -> AnkiUserSyncQueueJob:
        """Yield a live claim without reporting progress or spending a retry."""

        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery cannot use generic deferral")
        if not isinstance(reason, AnkiUserSyncWaitReason):
            raise TypeError("sync wait reason must be an AnkiUserSyncWaitReason")
        now = _utc_now()
        not_before_at = _utc_after(SYNC_QUEUE_WAIT_RETRY_SECONDS)
        message = _WAIT_MESSAGES[reason]
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_running_job(connection, job, now=now)
                # A request can arrive while this claim is awaiting admission.
                # Keep one pending survivor and rebind its follow-up outcomes
                # without changing their progress or postcondition evidence.
                self._supersede_pending_jobs(
                    connection,
                    survivor_job_id=job.id,
                    app_user_id=job.app_user_id,
                    work_kind=job.work_kind,
                    now=now,
                )
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'pending',
                        attempts = MAX(0, attempts - 1),
                        updated_at = ?,
                        not_before_at = ?,
                        error_text = ?,
                        finished_at = '',
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id = ?
                      AND status = 'running'
                      AND lease_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        now,
                        not_before_at,
                        message,
                        job.id,
                        job.lease_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"sync queue lease is no longer owned: {job.id}"
                    )
                self._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status="pending",
                    error=message,
                    registration_payload_json=None,
                    require_account=True,
                    promote_registration=False,
                    touch_sync_timestamp=False,
                )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    def defer(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        delay_seconds: int,
        registration_payload_json: str | None,
        work_kind: AnkiUserSyncWorkKind | None = None,
    ) -> AnkiUserSyncQueueJob:
        """Persist sync state and yield media work without consuming an attempt."""

        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery cannot use generic deferral")
        now = _utc_now()
        not_before_at = _utc_after(max(1, int(delay_seconds)))
        next_kind = (
            job.work_kind if work_kind is None else AnkiUserSyncWorkKind(work_kind)
        )
        if next_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server-download recovery cannot use generic deferral")
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_running_job(connection, job, now=now)
                self._supersede_pending_jobs(
                    connection,
                    survivor_job_id=job.id,
                    app_user_id=job.app_user_id,
                    work_kind=next_kind,
                    now=now,
                )
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'pending',
                        attempts = MAX(0, attempts - 1),
                        updated_at = ?,
                        not_before_at = ?,
                        work_kind = ?,
                        error_text = '',
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id = ?
                      AND status = 'running'
                      AND lease_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        now,
                        not_before_at,
                        next_kind.value,
                        job.id,
                        job.lease_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"sync queue lease is no longer owned: {job.id}"
                    )
                self._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status="pending",
                    error="",
                    registration_payload_json=registration_payload_json,
                    require_account=True,
                    promote_registration=True,
                )
                self._update_mutation_outcomes(
                    connection,
                    sync_job_id=job.id,
                    sync_state="media_pending",
                    failure=None,
                )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    def schedule_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        work_kind: AnkiUserSyncWorkKind,
        delay_seconds: int,
        error: str = "",
    ) -> AnkiUserSyncQueueJob:
        """Schedule a phase and atomically project its account-visible state."""

        now = _utc_now()
        not_before_at = (
            _utc_after(max(1, int(delay_seconds))) if int(delay_seconds) > 0 else ""
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                next_kind = AnkiUserSyncWorkKind(work_kind)
                if (
                    job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
                    or next_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
                ):
                    raise ValueError(
                        "server-download recovery requires its specialized lifecycle"
                    )
                current = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ? AND app_user_id = ?",
                    (job.id, job.app_user_id),
                ).fetchone()
                if (
                    current is not None
                    and AnkiUserSyncWorkKind(str(current["work_kind"]))
                    is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY
                ):
                    raise ValueError(
                        "server-download recovery requires its specialized lifecycle"
                    )
                if current is None or str(current["status"]) != "pending":
                    scheduled = self.enqueue_in_transaction(
                        connection,
                        app_user_id=job.app_user_id,
                        profile_count=job.profile_count,
                        max_attempts=job.max_attempts,
                        work_kind=next_kind,
                        delay_seconds=delay_seconds,
                    )
                    row = connection.execute(
                        f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                        (scheduled.id,),
                    ).fetchone()
                else:
                    self._supersede_pending_jobs(
                        connection,
                        survivor_job_id=job.id,
                        app_user_id=job.app_user_id,
                        work_kind=next_kind,
                        now=now,
                    )
                    cursor = connection.execute(
                        f"""
                        UPDATE {SYNC_QUEUE_TABLE}
                        SET work_kind = ?,
                            not_before_at = ?,
                            updated_at = ?
                        WHERE id = ?
                          AND app_user_id = ?
                          AND status = 'pending'
                        """,
                        (
                            next_kind.value,
                            not_before_at,
                            now,
                            job.id,
                            job.app_user_id,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise AnkiUserSyncLeaseLostError(
                            f"sync queue job changed during scheduling: {job.id}"
                        )
                    row = connection.execute(
                        f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                        (job.id,),
                    ).fetchone()
                if row is None:
                    raise LookupError("scheduled sync queue job was not persisted")
                connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET error_text = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND app_user_id = ?
                      AND status = 'pending'
                    """,
                    (error[:2000], now, str(row["id"]), job.app_user_id),
                )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (str(row["id"]),),
                ).fetchone()
                if row is None:
                    raise LookupError("scheduled sync queue job disappeared")
                if next_kind is AnkiUserSyncWorkKind.MEDIA:
                    self._update_mutation_outcomes(
                        connection,
                        sync_job_id=str(row["id"]),
                        sync_state="media_pending",
                        failure=None,
                    )
                self._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status="pending",
                    error=error,
                    registration_payload_json=None,
                    require_account=False,
                    promote_registration=False,
                )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    def reconcile_foreground_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        mutation_id: str,
        operation_name: str,
        error_code: str,
        error_type: str,
        error_text: str,
    ) -> MutationRecoveryReconciliation:
        """Re-arm pending recovery unless a worker already published its result."""

        if job.work_kind is not AnkiUserSyncWorkKind.MUTATION_RECOVERY:
            raise ValueError("foreground reconciliation requires a recovery job")
        cleaned_mutation_id = mutation_id.strip()
        cleaned_operation = operation_name.strip()
        if not cleaned_mutation_id or not cleaned_operation:
            raise ValueError("foreground reconciliation requires mutation identity")
        now = _utc_now()
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._recover_expired_leases(connection, now)
                requested = connection.execute(
                    f"SELECT app_user_id FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if (
                    requested is not None
                    and int(requested["app_user_id"]) != job.app_user_id
                ):
                    raise PermissionError(
                        "foreground recovery job belongs to another user"
                    )
                outcome = connection.execute(
                    """
                    SELECT commit_state,
                           sync_state,
                           sync_job_id,
                           error_code,
                           error_type,
                           error_text
                    FROM anki_mutation_outcomes
                    WHERE mutation_id = ?
                      AND app_user_id = ?
                      AND operation_name = ?
                    """,
                    (
                        cleaned_mutation_id,
                        job.app_user_id,
                        cleaned_operation,
                    ),
                ).fetchone()
                if outcome is None:
                    owned_elsewhere = connection.execute(
                        """
                        SELECT 1
                        FROM anki_mutation_outcomes
                        WHERE mutation_id = ?
                        """,
                        (cleaned_mutation_id,),
                    ).fetchone()
                    if owned_elsewhere is not None:
                        raise PermissionError(
                            "foreground mutation belongs to another operation"
                        )
                    raise LookupError(
                        f"mutation outcome not found: {cleaned_mutation_id}"
                    )
                if str(outcome["commit_state"]) != "committed":
                    raise RuntimeError(
                        "foreground recovery requires a committed mutation"
                    )
                authoritative_job_id = str(outcome["sync_job_id"])
                if not authoritative_job_id:
                    raise RuntimeError(
                        "foreground recovery mutation has no durable job"
                    )
                authoritative = connection.execute(
                    f"""
                    SELECT *
                    FROM {SYNC_QUEUE_TABLE}
                    WHERE id = ? AND app_user_id = ?
                    """,
                    (authoritative_job_id, job.app_user_id),
                ).fetchone()
                if authoritative is None:
                    foreign_job = connection.execute(
                        f"SELECT app_user_id FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                        (authoritative_job_id,),
                    ).fetchone()
                    if foreign_job is not None:
                        raise PermissionError(
                            "authoritative recovery job belongs to another user"
                        )
                persisted_state = str(outcome["sync_state"])
                if (
                    persisted_state == "pending"
                    and authoritative is not None
                    and str(authoritative["status"]) == "pending"
                    and str(authoritative["work_kind"])
                    == AnkiUserSyncWorkKind.MUTATION_RECOVERY.value
                ):
                    cursor = connection.execute(
                        f"""
                        UPDATE {SYNC_QUEUE_TABLE}
                        SET not_before_at = '',
                            error_text = ?,
                            updated_at = ?
                        WHERE id = ?
                          AND app_user_id = ?
                          AND work_kind = ?
                          AND status = 'pending'
                        """,
                        (
                            error_text[:2000],
                            now,
                            authoritative_job_id,
                            job.app_user_id,
                            AnkiUserSyncWorkKind.MUTATION_RECOVERY.value,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise AnkiUserSyncLeaseLostError(
                            "recovery job changed during foreground reconciliation"
                        )
                    cursor = connection.execute(
                        """
                        UPDATE anki_mutation_outcomes
                        SET error_code = ?,
                            error_type = ?,
                            error_text = ?,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE mutation_id = ?
                          AND app_user_id = ?
                          AND operation_name = ?
                          AND commit_state = 'committed'
                          AND sync_state = 'pending'
                          AND sync_job_id = ?
                        """,
                        (
                            error_code.strip(),
                            error_type.strip(),
                            error_text[:2000],
                            cleaned_mutation_id,
                            job.app_user_id,
                            cleaned_operation,
                            authoritative_job_id,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise AnkiUserSyncLeaseLostError(
                            "mutation changed during foreground reconciliation"
                        )
                    self._update_account_projection(
                        connection,
                        app_user_id=job.app_user_id,
                        completed_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                        queue_status="pending",
                        error=error_text,
                        registration_payload_json=None,
                        require_account=False,
                        promote_registration=False,
                    )
                    reconciliation = MutationRecoveryReconciliation(
                        state=MutationRecoveryReconciliationState.PENDING,
                        sync_job_id=authoritative_job_id,
                        error_code=error_code.strip(),
                        error_type=error_type.strip(),
                        error_text=error_text[:2000],
                    )
                else:
                    reconciliation = self._authoritative_reconciliation(
                        connection,
                        outcome=outcome,
                        authoritative=authoritative,
                        app_user_id=job.app_user_id,
                        mutation_id=cleaned_mutation_id,
                        operation_name=cleaned_operation,
                        fallback_error=error_text,
                    )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return reconciliation

    def cancel_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        error: str,
    ) -> PendingCancellation:
        """Cancel recovery or report the authoritative state after a race."""

        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError(
                "server-download recovery requires its specialized lifecycle"
            )
        now = _utc_now()
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                current = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ? AND app_user_id = ?",
                    (job.id, job.app_user_id),
                ).fetchone()
                if current is None:
                    authoritative = self._active_job_for_kind(
                        connection,
                        app_user_id=job.app_user_id,
                        work_kind=job.work_kind,
                    )
                    result = PendingCancellation(
                        state=PendingCancellationState.MISSING,
                        requested_job_id=job.id,
                        observed_job=None,
                        authoritative_job=authoritative,
                    )
                    self._update_account_projection(
                        connection,
                        app_user_id=job.app_user_id,
                        completed_kind=job.work_kind,
                        queue_status=_cancellation_projection_status(authoritative),
                        error=error,
                        registration_payload_json=None,
                        require_account=False,
                        promote_registration=False,
                    )
                    self.commit(connection)
                    return result
                observed = _job_from_row(current)
                if observed.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
                    raise ValueError(
                        "server-download recovery requires its specialized lifecycle"
                    )
                if observed.status != "pending":
                    replacement = (
                        self._active_job_for_kind(
                            connection,
                            app_user_id=job.app_user_id,
                            work_kind=observed.work_kind,
                            exclude_job_id=job.id,
                        )
                        if observed.status == "superseded"
                        else None
                    )
                    state = PendingCancellationState(observed.status)
                    result = PendingCancellation(
                        state=state,
                        requested_job_id=job.id,
                        observed_job=observed,
                        authoritative_job=replacement or observed,
                        terminal_error=(
                            observed.error_text if observed.status == "failed" else ""
                        ),
                    )
                    self._update_account_projection(
                        connection,
                        app_user_id=job.app_user_id,
                        completed_kind=observed.work_kind,
                        queue_status=_cancellation_projection_status(
                            result.authoritative_job
                        ),
                        error=result.terminal_error or error,
                        registration_payload_json=None,
                        require_account=False,
                        promote_registration=False,
                    )
                    self.commit(connection)
                    return result
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = 'failed',
                        error_text = ?,
                        updated_at = ?,
                        finished_at = ?,
                        not_before_at = ''
                    WHERE id = ?
                      AND app_user_id = ?
                      AND status = 'pending'
                    """,
                    (error[:2000], now, now, job.id, job.app_user_id),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"sync queue job is no longer pending: {job.id}"
                    )
                connection.execute(
                    """
                    UPDATE anki_mutation_outcomes
                    SET sync_state = 'blocked',
                        error_text = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE sync_job_id = ?
                    """,
                    (error[:2000], job.id),
                )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
                self._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status="blocked",
                    error=error,
                    registration_payload_json=None,
                    require_account=False,
                    promote_registration=False,
                )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        cancelled = _job_from_row(row)
        return PendingCancellation(
            state=PendingCancellationState.APPLIED,
            requested_job_id=job.id,
            observed_job=cancelled,
            authoritative_job=cancelled,
            terminal_error=cancelled.error_text,
        )

    def has_media_job_for_reconciliation(self, app_user_id: int) -> bool:
        """Read media publication state without a global history window or mutation."""

        with self.connection() as connection:
            row = connection.execute(
                f"""
                SELECT 1 FROM {SYNC_QUEUE_TABLE}
                WHERE app_user_id = ? AND work_kind = 'media'
                  AND status IN ('pending', 'running', 'succeeded', 'failed')
                LIMIT 1
                """,
                (app_user_id,),
            ).fetchone()
        return row is not None

    def list_jobs(self, *, limit: int = 50) -> list[AnkiUserSyncQueueJob]:
        """Return recent sync queue jobs."""

        with self.connection() as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM {SYNC_QUEUE_TABLE}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_job_from_row(row) for row in rows]

    def has_active_lease(self, app_user_id: int) -> bool:
        """Return whether a non-expired worker lease owns this user."""

        now = _utc_now()
        with self.connection() as connection:
            self._recover_expired_leases(connection, now)
            row = connection.execute(
                f"""
                SELECT 1
                FROM {SYNC_QUEUE_TABLE}
                WHERE app_user_id = ?
                  AND status = 'running'
                  AND lease_token <> ''
                  AND lease_expires_at > ?
                LIMIT 1
                """,
                (int(app_user_id), now),
            ).fetchone()
            self.commit(connection)
        return row is not None

    def has_unfinished_mutation_recovery(self, app_user_id: int) -> bool:
        """Return whether queued mutation recovery could still replay local writes."""

        now = _utc_now()
        with self.connection() as connection:
            self._recover_expired_leases(connection, now)
            row = connection.execute(
                f"""
                SELECT 1
                FROM {SYNC_QUEUE_TABLE}
                WHERE app_user_id = ?
                  AND work_kind = ?
                  AND status IN ('pending', 'running')
                LIMIT 1
                """,
                (
                    int(app_user_id),
                    AnkiUserSyncWorkKind.MUTATION_RECOVERY.value,
                ),
            ).fetchone()
            self.commit(connection)
        return row is not None

    def has_unfinished_sync(self, app_user_id: int) -> bool:
        """Return whether any queued work still depends on the user's targets."""

        now = _utc_now()
        with self.connection() as connection:
            self._recover_expired_leases(connection, now)
            row = connection.execute(
                f"""
                SELECT 1
                FROM {SYNC_QUEUE_TABLE}
                WHERE app_user_id = ?
                  AND status IN ('pending', 'running')
                LIMIT 1
                """,
                (int(app_user_id),),
            ).fetchone()
            self.commit(connection)
        return row is not None

    def has_unresolved_mutation_intent(self, app_user_id: int) -> bool:
        """Return whether an unresolved mutation globally fences sync."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM anki_mutation_outcomes
                WHERE app_user_id = ?
                  AND (
                      (
                          commit_state = 'armed'
                          AND sync_state <> 'discarded_by_server_recovery'
                      )
                      OR (
                          commit_state = 'committed'
                          AND sync_state = 'blocked'
                      )
                  )
                LIMIT 1
                """,
                (int(app_user_id),),
            ).fetchone()
        return row is not None

    def postconditions_for_sync_job(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> tuple[MutationPostcondition, ...]:
        """Return strict post-sync proofs owned by one recovery job."""

        cleaned_job_id = sync_job_id.strip()
        if not cleaned_job_id:
            raise ValueError("sync job id is required")
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT postcondition_json
                FROM anki_mutation_outcomes
                WHERE sync_job_id = ?
                  AND app_user_id = ?
                  AND postcondition_json <> ''
                ORDER BY created_at, mutation_id
                """,
                (cleaned_job_id, int(app_user_id)),
            ).fetchall()
        return tuple(
            parse_mutation_postcondition(str(row["postcondition_json"])) for row in rows
        )

    def project_collection_result(
        self,
        app_user_id: int,
        *,
        status: str,
        error: str = "",
    ) -> None:
        """Atomically derive account state after a foreground collection sync."""

        normalized_status = status.strip().lower()
        if normalized_status not in {
            "succeeded",
            "pending",
            "failed",
            "blocked",
        }:
            raise ValueError("collection result status is invalid")
        now = _utc_now()
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._recover_expired_leases(connection, now)
                if normalized_status == "succeeded":
                    self._resolve_pending_mutation_recovery(
                        connection,
                        app_user_id=int(app_user_id),
                        now=now,
                    )
                self._update_account_projection(
                    connection,
                    app_user_id=int(app_user_id),
                    completed_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    queue_status=normalized_status,
                    error=error,
                    registration_payload_json=None,
                    require_account=False,
                    promote_registration=False,
                )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)

    @classmethod
    def _resolve_pending_mutation_recovery(
        cls,
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        now: str,
    ) -> None:
        """Convert collection work proven by foreground sync into media work."""

        unverified_postcondition = connection.execute(
            """
            SELECT 1
            FROM anki_mutation_outcomes
            WHERE app_user_id = ?
              AND commit_state = 'committed'
              AND sync_state = 'pending'
              AND postcondition_json <> ''
            LIMIT 1
            """,
            (app_user_id,),
        ).fetchone()
        if unverified_postcondition is not None:
            raise RuntimeError(
                "pending mutation recovery requires worker postcondition verification"
            )
        row = connection.execute(
            f"""
            SELECT *
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
            ORDER BY created_at, id
            LIMIT 1
            """,
            (app_user_id, AnkiUserSyncWorkKind.MUTATION_RECOVERY.value),
        ).fetchone()
        if row is None:
            return
        survivor_id = str(row["id"])
        cls._supersede_pending_jobs(
            connection,
            survivor_job_id=survivor_id,
            app_user_id=app_user_id,
            work_kind=AnkiUserSyncWorkKind.MEDIA,
            now=now,
        )
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET work_kind = ?,
                not_before_at = ?,
                error_text = '',
                updated_at = ?
            WHERE id = ?
              AND app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
            """,
            (
                AnkiUserSyncWorkKind.MEDIA.value,
                _utc_after(MEDIA_SYNC_RESUME_DELAY_SECONDS),
                now,
                survivor_id,
                app_user_id,
                AnkiUserSyncWorkKind.MUTATION_RECOVERY.value,
            ),
        )
        if cursor.rowcount != 1:
            raise AnkiUserSyncLeaseLostError(
                "pending mutation recovery changed during foreground sync"
            )
        cls._update_mutation_outcomes(
            connection,
            sync_job_id=survivor_id,
            sync_state="media_pending",
            failure=None,
        )

    def delete_for_user(self, app_user_id: int) -> None:
        """Delete all queued and historical sync jobs for one user."""

        with self.connection() as connection:
            connection.execute(
                f"DELETE FROM {SYNC_QUEUE_TABLE} WHERE app_user_id = ?",
                (int(app_user_id),),
            )
            self.commit(connection)

    def _complete(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        queue_status: str,
        failure: AnkiUserSyncFailure | None,
        registration_payload_json: str | None,
    ) -> AnkiUserSyncQueueJob:
        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError(
                "server-download recovery requires its specialized lifecycle"
            )
        now = _utc_now()
        error = failure.message if failure is not None else ""
        retry_not_before_at = (
            _utc_after(_retry_delay_seconds(job.attempts))
            if queue_status == "pending"
            else ""
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                self._require_owned_running_job(connection, job, now=now)
                if queue_status == "pending":
                    followup = self._pending_followup(
                        connection,
                        app_user_id=job.app_user_id,
                        work_kind=job.work_kind,
                        exclude_job_id=job.id,
                    )
                    if followup is not None:
                        row = self._supersede_running_retry_into_followup(
                            connection,
                            job=job,
                            followup=followup,
                            failure=failure,
                            retry_not_before_at=retry_not_before_at,
                            now=now,
                        )
                        self._update_account_projection(
                            connection,
                            app_user_id=job.app_user_id,
                            completed_kind=job.work_kind,
                            queue_status="pending",
                            error=error,
                            registration_payload_json=None,
                            require_account=False,
                            promote_registration=False,
                        )
                        self.commit(connection)
                        return _job_from_row(row)
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = ?,
                        error_text = ?,
                        updated_at = ?,
                        finished_at = CASE
                            WHEN ? IN ('succeeded', 'failed') THEN ?
                            ELSE ''
                        END,
                        lease_token = '',
                        lease_expires_at = '',
                        not_before_at = ?
                    WHERE id = ?
                      AND status = 'running'
                      AND lease_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        queue_status,
                        error[:2000],
                        now,
                        queue_status,
                        now,
                        retry_not_before_at,
                        job.id,
                        job.lease_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        f"sync queue lease is no longer owned: {job.id}"
                    )
                row = connection.execute(
                    f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
                    (job.id,),
                ).fetchone()
                if row is None:
                    raise LookupError(f"sync queue job not found: {job.id}")
                self._update_mutation_outcomes(
                    connection,
                    sync_job_id=job.id,
                    sync_state=_mutation_sync_state(
                        job.work_kind,
                        queue_status,
                        failure=failure,
                    ),
                    failure=failure if queue_status != "succeeded" else None,
                )
                self._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status=(
                        "blocked" if failure is not None
                        and failure.error_code == "full_sync_required"
                        else queue_status
                    ),
                    error=error,
                    registration_payload_json=registration_payload_json,
                    require_account=queue_status == "succeeded",
                    promote_registration=queue_status == "succeeded",
                )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return _job_from_row(row)

    @classmethod
    def _recover_expired_leases(
        cls,
        connection: sqlite3.Connection,
        now: str,
    ) -> None:
        expired = connection.execute(
            f"""
            SELECT *
            FROM {SYNC_QUEUE_TABLE}
            WHERE status = 'running'
              AND (lease_expires_at = '' OR lease_expires_at <= ?)
            ORDER BY created_at, id
            """,
            (now,),
        ).fetchall()
        for row in expired:
            job = _job_from_row(row)
            terminal = job.attempts >= job.max_attempts
            queue_status = "failed" if terminal else "pending"
            not_before_at = (
                "" if terminal else _utc_after(_retry_delay_seconds(job.attempts))
            )
            failure = AnkiUserSyncFailure(
                message=LEASE_EXPIRED_ERROR,
                error_code=_LEASE_EXPIRED_ERROR_CODE,
                error_type=_LEASE_EXPIRED_ERROR_TYPE,
                retryable=not terminal,
            )
            if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
                receipt = connection.execute(
                    """
                    SELECT phase
                    FROM anki_server_download_recoveries
                    WHERE sync_job_id = ? AND app_user_id = ?
                    """,
                    (job.id, job.app_user_id),
                ).fetchone()
                if receipt is None:
                    raise RuntimeError(
                        "expired server-download recovery has no receipt"
                    )
                if str(receipt["phase"]) == "completed":
                    cursor = connection.execute(
                        f"""
                        UPDATE {SYNC_QUEUE_TABLE}
                        SET status = 'succeeded',
                            error_text = '',
                            updated_at = ?,
                            finished_at = ?,
                            not_before_at = '',
                            lease_token = '',
                            lease_expires_at = ''
                        WHERE id = ?
                          AND app_user_id = ?
                          AND work_kind = 'server_download_recovery'
                          AND status = 'running'
                          AND (lease_expires_at = '' OR lease_expires_at <= ?)
                        """,
                        (now, now, job.id, job.app_user_id, now),
                    )
                    if cursor.rowcount != 1:
                        raise AnkiUserSyncLeaseLostError(
                            "completed server-download recovery lease changed"
                        )
                    continue
                cursor = connection.execute(
                    f"""
                    UPDATE {SYNC_QUEUE_TABLE}
                    SET status = ?,
                        error_text = ?,
                        updated_at = ?,
                        finished_at = ?,
                        not_before_at = ?,
                        lease_token = '',
                        lease_expires_at = ''
                    WHERE id = ?
                      AND app_user_id = ?
                      AND work_kind = 'server_download_recovery'
                      AND status = 'running'
                      AND (lease_expires_at = '' OR lease_expires_at <= ?)
                    """,
                    (
                        queue_status,
                        LEASE_EXPIRED_ERROR,
                        now,
                        now if terminal else "",
                        not_before_at,
                        job.id,
                        job.app_user_id,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AnkiUserSyncLeaseLostError(
                        "expired server-download recovery lease changed"
                    )
                receipt_cursor = connection.execute(
                    """
                    UPDATE anki_server_download_recoveries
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
                        _LEASE_EXPIRED_ERROR_CODE,
                        _LEASE_EXPIRED_ERROR_TYPE,
                        now,
                        job.id,
                        job.app_user_id,
                    ),
                )
                if receipt_cursor.rowcount != 1:
                    raise RuntimeError(
                        "expired server-download recovery has no active receipt"
                    )
                continue
            followup = cls._pending_followup(
                connection,
                app_user_id=job.app_user_id,
                work_kind=job.work_kind,
                exclude_job_id=job.id,
            )
            if followup is not None:
                cls._supersede_expired_retry_into_followup(
                    connection,
                    job=job,
                    followup=followup,
                    failure=failure,
                    retry_not_before_at=_utc_after(_retry_delay_seconds(job.attempts)),
                    now=now,
                )
                cls._update_account_projection(
                    connection,
                    app_user_id=job.app_user_id,
                    completed_kind=job.work_kind,
                    queue_status="pending",
                    error=LEASE_EXPIRED_ERROR,
                    registration_payload_json=None,
                    require_account=False,
                    promote_registration=False,
                )
                continue
            cursor = connection.execute(
                f"""
                UPDATE {SYNC_QUEUE_TABLE}
                SET status = ?,
                    error_text = ?,
                    updated_at = ?,
                    finished_at = ?,
                    not_before_at = ?,
                    lease_token = '',
                    lease_expires_at = ''
                WHERE id = ?
                  AND status = 'running'
                  AND (lease_expires_at = '' OR lease_expires_at <= ?)
                """,
                (
                    queue_status,
                    LEASE_EXPIRED_ERROR,
                    now,
                    now if terminal else "",
                    not_before_at,
                    job.id,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                raise AnkiUserSyncLeaseLostError(
                    f"expired sync queue lease changed during recovery: {job.id}"
                )
            cls._update_mutation_outcomes(
                connection,
                sync_job_id=job.id,
                sync_state=_mutation_sync_state(
                    job.work_kind,
                    queue_status,
                    failure=failure,
                ),
                failure=failure,
            )
            cls._update_account_projection(
                connection,
                app_user_id=job.app_user_id,
                completed_kind=job.work_kind,
                queue_status=queue_status,
                error=LEASE_EXPIRED_ERROR,
                registration_payload_json=None,
                require_account=False,
                promote_registration=False,
            )

    @staticmethod
    def _pending_followup(
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        work_kind: AnkiUserSyncWorkKind,
        exclude_job_id: str,
    ) -> AnkiUserSyncQueueJob | None:
        row = connection.execute(
            f"""
            SELECT *
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
              AND id <> ?
            ORDER BY created_at, id
            LIMIT 1
            """,
            (app_user_id, work_kind.value, exclude_job_id),
        ).fetchone()
        return None if row is None else _job_from_row(row)

    @classmethod
    def _supersede_running_retry_into_followup(
        cls,
        connection: sqlite3.Connection,
        *,
        job: AnkiUserSyncQueueJob,
        followup: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure | None,
        retry_not_before_at: str,
        now: str,
    ) -> sqlite3.Row:
        if failure is None:
            raise ValueError("retry coalescing requires a failure")
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET status = 'superseded',
                error_text = ?,
                updated_at = ?,
                finished_at = ?,
                not_before_at = '',
                lease_token = '',
                lease_expires_at = ''
            WHERE id = ?
              AND status = 'running'
              AND lease_token = ?
              AND lease_expires_at > ?
            """,
            (
                cls._coalesced_retry_error(followup.id, failure),
                now,
                now,
                job.id,
                job.lease_token,
                now,
            ),
        )
        if cursor.rowcount != 1:
            raise AnkiUserSyncLeaseLostError(
                f"sync queue lease is no longer owned: {job.id}"
            )
        return cls._finish_retry_coalescing(
            connection,
            job=job,
            followup=followup,
            failure=failure,
            retry_not_before_at=retry_not_before_at,
            now=now,
        )

    @classmethod
    def _supersede_expired_retry_into_followup(
        cls,
        connection: sqlite3.Connection,
        *,
        job: AnkiUserSyncQueueJob,
        followup: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
        retry_not_before_at: str,
        now: str,
    ) -> sqlite3.Row:
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET status = 'superseded',
                error_text = ?,
                updated_at = ?,
                finished_at = ?,
                not_before_at = '',
                lease_token = '',
                lease_expires_at = ''
            WHERE id = ?
              AND status = 'running'
              AND (lease_expires_at = '' OR lease_expires_at <= ?)
            """,
            (
                cls._coalesced_retry_error(followup.id, failure),
                now,
                now,
                job.id,
                now,
            ),
        )
        if cursor.rowcount != 1:
            raise AnkiUserSyncLeaseLostError(
                f"expired sync queue lease changed during recovery: {job.id}"
            )
        return cls._finish_retry_coalescing(
            connection,
            job=job,
            followup=followup,
            failure=failure,
            retry_not_before_at=retry_not_before_at,
            now=now,
        )

    @classmethod
    def _finish_retry_coalescing(
        cls,
        connection: sqlite3.Connection,
        *,
        job: AnkiUserSyncQueueJob,
        followup: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
        retry_not_before_at: str,
        now: str,
    ) -> sqlite3.Row:
        cls._update_mutation_outcomes(
            connection,
            sync_job_id=job.id,
            replacement_job_id=followup.id,
            sync_state=_mutation_sync_state(job.work_kind, "pending", failure=failure),
            failure=failure,
        )
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET not_before_at = CASE
                    WHEN not_before_at = '' THEN ''
                    WHEN not_before_at <= ? THEN not_before_at
                    ELSE ?
                END,
                updated_at = ?
            WHERE id = ?
              AND app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
            """,
            (
                retry_not_before_at,
                retry_not_before_at,
                now,
                followup.id,
                job.app_user_id,
                job.work_kind.value,
            ),
        )
        if cursor.rowcount != 1:
            raise AnkiUserSyncLeaseLostError(
                f"pending sync follow-up changed during coalescing: {followup.id}"
            )
        row = connection.execute(
            f"SELECT * FROM {SYNC_QUEUE_TABLE} WHERE id = ?",
            (followup.id,),
        ).fetchone()
        if row is None:
            raise LookupError(f"sync queue job not found: {followup.id}")
        return row

    @staticmethod
    def _coalesced_retry_error(
        followup_job_id: str,
        failure: AnkiUserSyncFailure,
    ) -> str:
        return (f"retry coalesced into sync job {followup_job_id}: {failure.message}")[
            :2000
        ]

    @staticmethod
    def _update_mutation_outcomes(
        connection: sqlite3.Connection,
        *,
        sync_job_id: str,
        sync_state: str,
        failure: AnkiUserSyncFailure | None,
        replacement_job_id: str | None = None,
    ) -> None:
        connection.execute(
            """
            UPDATE anki_mutation_outcomes
            SET sync_job_id = COALESCE(?, sync_job_id),
                sync_state = ?,
                error_code = ?,
                error_type = ?,
                error_text = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE sync_job_id = ?
            """,
            (
                replacement_job_id,
                sync_state,
                failure.error_code if failure is not None else "",
                failure.error_type if failure is not None else "",
                failure.message[:2000] if failure is not None else "",
                sync_job_id,
            ),
        )

    @staticmethod
    def _update_account_projection(
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        completed_kind: AnkiUserSyncWorkKind,
        queue_status: str,
        error: str,
        registration_payload_json: str | None,
        require_account: bool,
        promote_registration: bool,
        touch_sync_timestamp: bool = True,
    ) -> None:
        account = connection.execute(
            """
            SELECT registration_status, sync_status, last_sync_error
            FROM anki_accounts
            WHERE app_user_id = ?
            """,
            (app_user_id,),
        ).fetchone()
        if account is None:
            if require_account:
                raise LookupError(
                    f"registered Anki account not found for app user: {app_user_id}"
                )
            return
        if str(account["registration_status"]) == "maintenance":
            return
        active = connection.execute(
            f"""
            SELECT work_kind, error_text
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND status IN ('pending', 'running')
            ORDER BY updated_at DESC, created_at DESC, id DESC
            """,
            (app_user_id,),
        ).fetchall()
        collection_errors = [
            str(row["error_text"])
            for row in active
            if str(row["work_kind"])
            in {
                AnkiUserSyncWorkKind.ACCOUNT.value,
                AnkiUserSyncWorkKind.MUTATION_RECOVERY.value,
            }
            and str(row["error_text"])
        ]
        has_collection = any(
            str(row["work_kind"])
            in {
                AnkiUserSyncWorkKind.ACCOUNT.value,
                AnkiUserSyncWorkKind.MUTATION_RECOVERY.value,
            }
            for row in active
        )
        media_errors = [
            str(row["error_text"])
            for row in active
            if str(row["work_kind"]) == AnkiUserSyncWorkKind.MEDIA.value
            and str(row["error_text"])
        ]
        has_media = any(
            str(row["work_kind"]) == AnkiUserSyncWorkKind.MEDIA.value for row in active
        )
        current_status = str(account["sync_status"])
        current_error = str(account["last_sync_error"])
        unresolved_intent = connection.execute(
            """
            SELECT commit_state, error_text
            FROM anki_mutation_outcomes
            WHERE app_user_id = ?
              AND (
                  (
                      commit_state = 'armed'
                      AND sync_state <> 'discarded_by_server_recovery'
                  )
                  OR (
                      commit_state = 'committed'
                      AND sync_state = 'blocked'
                  )
              )
            ORDER BY CASE commit_state WHEN 'armed' THEN 0 ELSE 1 END,
                     updated_at DESC,
                     mutation_id DESC
            LIMIT 1
            """,
            (app_user_id,),
        ).fetchone()
        is_collection = completed_kind in {
            AnkiUserSyncWorkKind.ACCOUNT,
            AnkiUserSyncWorkKind.MUTATION_RECOVERY,
        }
        if unresolved_intent is not None:
            projected_status = "blocked"
            projected_error = (
                _UNRESOLVED_MUTATION_ERROR
                if str(unresolved_intent["commit_state"]) == "armed"
                else str(unresolved_intent["error_text"])
                or error
                or _UNRESOLVED_MUTATION_ERROR
            )
        elif queue_status == "blocked":
            # A media continuation can also discover a collection conflict.
            # Do not turn that terminal result into media_failed or succeeded.
            projected_status = "blocked"
            projected_error = error
        elif has_collection:
            projected_status = "pending"
            projected_error = (
                collection_errors[0]
                if collection_errors
                else error
                if is_collection and queue_status != "succeeded"
                else ""
            )
        elif (
            completed_kind is AnkiUserSyncWorkKind.MEDIA
            and current_status in {"failed", "blocked"}
        ):
            projected_status = current_status
            projected_error = current_error
        elif is_collection and queue_status in {"blocked", "failed"}:
            projected_status = queue_status
            projected_error = error
        elif has_media:
            projected_status = "media_pending"
            projected_error = (
                media_errors[0]
                if media_errors
                else error
                if completed_kind is AnkiUserSyncWorkKind.MEDIA
                and queue_status != "succeeded"
                else ""
            )
        elif completed_kind is AnkiUserSyncWorkKind.MEDIA and queue_status == "failed":
            projected_status = "media_failed"
            projected_error = error
        else:
            projected_status = "succeeded"
            projected_error = ""
        cursor = connection.execute(
            """
            UPDATE anki_accounts
            SET last_sync_at = CASE
                    WHEN ? THEN CURRENT_TIMESTAMP
                    ELSE last_sync_at
                END,
                last_successful_sync_at = CASE
                    WHEN ? THEN CURRENT_TIMESTAMP
                    ELSE last_successful_sync_at
                END,
                sync_status = ?,
                last_sync_error = ?,
                registration_status = CASE
                    WHEN ? AND registration_status = 'syncing'
                    THEN 'registered'
                    ELSE registration_status
                END,
                registration_payload_json = COALESCE(
                    ?,
                    registration_payload_json
                ),
                updated_at = CURRENT_TIMESTAMP
            WHERE app_user_id = ?
              AND registration_status <> 'maintenance'
            """,
            (
                touch_sync_timestamp,
                touch_sync_timestamp and is_collection
                and (queue_status == "succeeded" or promote_registration),
                projected_status,
                projected_error[:2000],
                promote_registration,
                registration_payload_json,
                app_user_id,
            ),
        )
        if cursor.rowcount != 1:
            authoritative = connection.execute(
                """
                SELECT registration_status
                FROM anki_accounts
                WHERE app_user_id = ?
                """,
                (app_user_id,),
            ).fetchone()
            if (
                authoritative is not None
                and str(authoritative["registration_status"]) == "maintenance"
            ):
                return
            raise AnkiUserSyncLeaseLostError(
                f"account sync projection changed during completion: {app_user_id}"
            )

    @staticmethod
    def _require_registered_account(
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
    ) -> None:
        account = connection.execute(
            """
            SELECT 1
            FROM anki_accounts
            WHERE app_user_id = ?
              AND registration_status = 'registered'
            """,
            (app_user_id,),
        ).fetchone()
        if account is None:
            raise LookupError("AnkiWeb registration is required before syncing.")

    @staticmethod
    def _require_owned_running_job(
        connection: sqlite3.Connection,
        job: AnkiUserSyncQueueJob,
        *,
        now: str,
    ) -> None:
        row = connection.execute(
            f"""
            SELECT id
            FROM {SYNC_QUEUE_TABLE}
            WHERE id = ?
              AND app_user_id = ?
              AND work_kind = ?
              AND status = 'running'
              AND lease_token = ?
              AND lease_expires_at > ?
            """,
            (
                job.id,
                job.app_user_id,
                job.work_kind.value,
                job.lease_token,
                now,
            ),
        ).fetchone()
        if row is None:
            raise AnkiUserSyncLeaseLostError(
                f"sync queue lease is no longer owned: {job.id}"
            )

    @staticmethod
    def _require_server_download_recovery_job(
        job: AnkiUserSyncQueueJob,
    ) -> None:
        if job.work_kind is not AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("specialized lifecycle requires server-download recovery")

    @classmethod
    def _require_owned_server_download_recovery_lease(
        cls,
        connection: sqlite3.Connection,
        job: AnkiUserSyncQueueJob,
        *,
        lease_token: str,
        now: str,
    ) -> None:
        cls._require_server_download_recovery_job(job)
        cleaned_lease = lease_token.strip()
        if not cleaned_lease or cleaned_lease != job.lease_token:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery lease token changed"
            )
        row = connection.execute(
            f"""
            SELECT 1
            FROM {SYNC_QUEUE_TABLE} AS queue
            JOIN anki_server_download_recoveries AS recovery
              ON recovery.sync_job_id = queue.id
             AND recovery.app_user_id = queue.app_user_id
            WHERE queue.id = ?
              AND queue.app_user_id = ?
              AND queue.work_kind = 'server_download_recovery'
              AND queue.status = 'running'
              AND queue.lease_token = ?
              AND queue.lease_expires_at > ?
              AND recovery.phase IN (
                  'authorized', 'destination_prepared',
                  'collection_downloaded', 'media_pending'
              )
            """,
            (job.id, job.app_user_id, cleaned_lease, now),
        ).fetchone()
        if row is None:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery lease is no longer owned"
            )

    @classmethod
    def _require_owned_server_download_recovery(
        cls,
        connection: sqlite3.Connection,
        job: AnkiUserSyncQueueJob,
        *,
        lease_token: str,
        now: str,
        required_phase: str = "",
    ) -> None:
        cls._require_server_download_recovery_job(job)
        cleaned_lease = lease_token.strip()
        if not cleaned_lease or cleaned_lease != job.lease_token:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery lease token changed"
            )
        phase_sql = (
            "AND recovery.phase = ?"
            if required_phase
            else (
                "AND recovery.phase IN ('authorized', 'destination_prepared', "
                "'collection_downloaded', 'media_pending')"
            )
        )
        parameters: list[object] = [
            job.id,
            job.app_user_id,
            cleaned_lease,
            now,
        ]
        if required_phase:
            parameters.append(required_phase)
        row = connection.execute(
            f"""
            SELECT 1
            FROM {SYNC_QUEUE_TABLE} AS queue
            JOIN anki_server_download_recoveries AS recovery
              ON recovery.sync_job_id = queue.id
             AND recovery.app_user_id = queue.app_user_id
            JOIN anki_accounts AS account
              ON account.app_user_id = recovery.app_user_id
             AND account.account_id = recovery.account_id
             AND account.anki_runtime_id = recovery.source_runtime_id
             AND account.anki_profile_name = recovery.profile_name
            JOIN study_targets AS target
              ON target.target_id = recovery.target_id
             AND target.app_user_id = recovery.app_user_id
             AND target.anki_account_id = recovery.account_id
             AND target.deck_name = recovery.deck_name
             AND target.model_name = recovery.model_name
             AND target.enabled = 1
            JOIN study_target_selections AS selection
              ON selection.app_user_id = recovery.app_user_id
             AND selection.target_id = recovery.target_id
            WHERE queue.id = ?
              AND queue.app_user_id = ?
              AND queue.work_kind = 'server_download_recovery'
              AND queue.status = 'running'
              AND queue.lease_token = ?
              AND queue.lease_expires_at > ?
              {phase_sql}
              AND account.registration_status = 'maintenance'
              AND account.sync_status = recovery.maintenance_owner
            """,
            tuple(parameters),
        ).fetchone()
        if row is None:
            raise AnkiUserSyncLeaseLostError(
                "server-download recovery ownership is no longer exact"
            )

    @classmethod
    def _authoritative_reconciliation(
        cls,
        connection: sqlite3.Connection,
        *,
        outcome: sqlite3.Row,
        authoritative: sqlite3.Row | None,
        app_user_id: int,
        mutation_id: str,
        operation_name: str,
        fallback_error: str,
    ) -> MutationRecoveryReconciliation:
        """Return worker-published state without reopening terminal recovery."""

        sync_job_id = str(outcome["sync_job_id"])
        sync_state = str(outcome["sync_state"])
        error_code = str(outcome["error_code"])
        error_type = str(outcome["error_type"])
        error_text = str(outcome["error_text"])
        state_by_sync_state = {
            "synchronized": MutationRecoveryReconciliationState.SYNCHRONIZED,
            "media_pending": MutationRecoveryReconciliationState.MEDIA_PENDING,
            "remote_state_conflict": (
                MutationRecoveryReconciliationState.REMOTE_STATE_CONFLICT
            ),
            "blocked": MutationRecoveryReconciliationState.BLOCKED,
            "media_failed": MutationRecoveryReconciliationState.BLOCKED,
            "discarded_by_server_recovery": (
                MutationRecoveryReconciliationState.DISCARDED_BY_SERVER_RECOVERY
            ),
        }
        reconciled_state = state_by_sync_state.get(sync_state)
        if reconciled_state is not None:
            return MutationRecoveryReconciliation(
                state=reconciled_state,
                sync_job_id=sync_job_id,
                error_code=error_code,
                error_type=error_type,
                error_text=error_text,
            )

        if sync_state == "pending" and authoritative is not None:
            authoritative_kind = AnkiUserSyncWorkKind(str(authoritative["work_kind"]))
            authoritative_status = str(authoritative["status"])
            if (
                authoritative_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                and authoritative_status == "running"
            ):
                return MutationRecoveryReconciliation(
                    state=MutationRecoveryReconciliationState.PENDING,
                    sync_job_id=sync_job_id,
                    error_code=error_code,
                    error_type=error_type,
                    error_text=error_text,
                )
            if (
                authoritative_kind is AnkiUserSyncWorkKind.MEDIA
                and authoritative_status in {"pending", "running"}
            ):
                return MutationRecoveryReconciliation(
                    state=MutationRecoveryReconciliationState.MEDIA_PENDING,
                    sync_job_id=sync_job_id,
                    error_code=error_code,
                    error_type=error_type,
                    error_text=error_text,
                )
            if authoritative_status == "succeeded":
                return MutationRecoveryReconciliation(
                    state=MutationRecoveryReconciliationState.SYNCHRONIZED,
                    sync_job_id=sync_job_id,
                )

        missing_error = (
            error_text
            or (str(authoritative["error_text"]) if authoritative is not None else "")
            or "the durable mutation recovery job is unavailable"
        )
        cursor = connection.execute(
            """
            UPDATE anki_mutation_outcomes
            SET sync_state = 'blocked',
                error_code = 'sync_tracking_unavailable',
                error_type = 'MutationRecoveryJobUnavailable',
                error_text = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE mutation_id = ?
              AND app_user_id = ?
              AND operation_name = ?
              AND commit_state = 'committed'
              AND sync_state = 'pending'
              AND sync_job_id = ?
            """,
            (
                missing_error[:2000],
                mutation_id,
                app_user_id,
                operation_name,
                sync_job_id,
            ),
        )
        if cursor.rowcount != 1:
            raise AnkiUserSyncLeaseLostError(
                "mutation changed during foreground recovery failure"
            )
        cls._update_account_projection(
            connection,
            app_user_id=app_user_id,
            completed_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
            queue_status="blocked",
            error=missing_error,
            registration_payload_json=None,
            require_account=False,
            promote_registration=False,
        )
        return MutationRecoveryReconciliation(
            state=MutationRecoveryReconciliationState.BLOCKED,
            sync_job_id=sync_job_id,
            error_code="sync_tracking_unavailable",
            error_type="MutationRecoveryJobUnavailable",
            error_text=missing_error[:2000],
        )

    @staticmethod
    def _active_job_for_kind(
        connection: sqlite3.Connection,
        *,
        app_user_id: int,
        work_kind: AnkiUserSyncWorkKind,
        exclude_job_id: str = "",
    ) -> AnkiUserSyncQueueJob | None:
        row = connection.execute(
            f"""
            SELECT *
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND work_kind = ?
              AND status IN ('running', 'pending')
              AND id <> ?
            ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END,
                     created_at,
                     id
            LIMIT 1
            """,
            (app_user_id, work_kind.value, exclude_job_id),
        ).fetchone()
        return None if row is None else _job_from_row(row)

    @staticmethod
    def _supersede_pending_jobs(
        connection: sqlite3.Connection,
        *,
        survivor_job_id: str,
        app_user_id: int,
        work_kind: AnkiUserSyncWorkKind,
        now: str,
    ) -> None:
        rows = connection.execute(
            f"""
            SELECT id
            FROM {SYNC_QUEUE_TABLE}
            WHERE app_user_id = ?
              AND work_kind = ?
              AND status = 'pending'
              AND id <> ?
            ORDER BY created_at, id
            """,
            (app_user_id, work_kind.value, survivor_job_id),
        ).fetchall()
        superseded_ids = tuple(str(row["id"]) for row in rows)
        if not superseded_ids:
            return
        placeholders = ", ".join("?" for _job_id in superseded_ids)
        connection.execute(
            f"""
            UPDATE anki_mutation_outcomes
            SET sync_job_id = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE sync_job_id IN ({placeholders})
            """,
            (survivor_job_id, *superseded_ids),
        )
        cursor = connection.execute(
            f"""
            UPDATE {SYNC_QUEUE_TABLE}
            SET status = 'superseded',
                error_text = ?,
                updated_at = ?,
                finished_at = ?,
                not_before_at = '',
                lease_token = '',
                lease_expires_at = ''
            WHERE id IN ({placeholders})
              AND status = 'pending'
            """,
            (
                f"coalesced into sync job {survivor_job_id}",
                now,
                now,
                *superseded_ids,
            ),
        )
        if cursor.rowcount != len(superseded_ids):
            raise AnkiUserSyncLeaseLostError(
                "pending sync queue jobs changed during coalescing"
            )


def _job_from_row(row: sqlite3.Row) -> AnkiUserSyncQueueJob:
    return AnkiUserSyncQueueJob(
        id=str(row["id"]),
        app_user_id=int(row["app_user_id"]),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        error_text=str(row["error_text"]),
        profile_count=int(row["profile_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        started_at=str(row["started_at"]),
        finished_at=str(row["finished_at"]),
        lease_token=str(row["lease_token"]),
        lease_expires_at=str(row["lease_expires_at"]),
        work_kind=AnkiUserSyncWorkKind(str(row["work_kind"])),
        not_before_at=str(row["not_before_at"]),
    )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _utc_after(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(
        timespec="seconds"
    )


def _retry_delay_seconds(attempts: int) -> int:
    exponent = max(0, int(attempts) - 1)
    return min(
        SYNC_QUEUE_RETRY_BASE_DELAY_SECONDS * (2**exponent),
        SYNC_QUEUE_RETRY_MAX_DELAY_SECONDS,
    )


def _mutation_sync_state(
    work_kind: AnkiUserSyncWorkKind,
    queue_status: str,
    *,
    failure: AnkiUserSyncFailure | None,
) -> str:
    if queue_status == "succeeded":
        return "synchronized"
    if work_kind is AnkiUserSyncWorkKind.MEDIA:
        return "media_failed" if queue_status == "failed" else "media_pending"
    if (
        work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
        and queue_status == "failed"
        and failure is not None
        and failure.error_code == "remote_state_conflict"
    ):
        return "remote_state_conflict"
    return "blocked" if queue_status == "failed" else "pending"


def _cancellation_projection_status(
    authoritative_job: AnkiUserSyncQueueJob | None,
) -> str:
    """Project the authoritative queue state after foreground cancellation."""

    if authoritative_job is None:
        return "blocked"
    if authoritative_job.status == "succeeded":
        return "succeeded"
    if authoritative_job.status in {"pending", "running"}:
        return "pending"
    return "blocked"
