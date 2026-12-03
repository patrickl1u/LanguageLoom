"""SQLite persistence for committed Anki mutation outcomes."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
    mutation_postcondition_json,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationResult,
    PostWriteSyncState,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.sqlite_base import SqliteRepository


class UnresolvedMutationFenceError(RuntimeError):
    """Raised when another uncertain mutation already fences the user."""


class PendingMutationPostconditionError(RuntimeError):
    """Raised when a proven recovery must finish before another mutation."""


@dataclass(frozen=True, slots=True)
class PersistedMutationOutcome:
    """One durable mutation and its latest synchronization projection."""

    mutation_id: str
    app_user_id: int
    operation_name: str
    commit_state: str
    sync_state: str
    sync_job_id: str
    error_code: str
    error_type: str
    error_text: str
    postcondition_json: str


class SqliteCommittedMutationOutcomeStore(SqliteRepository):
    """Record committed mutation state before foreground sync begins."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        super().__init__(database, connection)

    def record(
        self,
        result: MutationResult,
        *,
        app_user_id: int,
        operation_name: str,
        sync_job_id: str = "",
        postcondition: MutationPostcondition | None = None,
    ) -> None:
        """Insert or advance one outcome without changing its ownership."""

        cleaned_operation = operation_name.strip()
        if not cleaned_operation:
            raise ValueError("mutation operation name is required")
        with self.connection() as connection:
            existing = connection.execute(
                """
                SELECT app_user_id, operation_name, postcondition_json
                FROM anki_mutation_outcomes
                WHERE mutation_id = ?
                """,
                (result.identity.operation_id,),
            ).fetchone()
            if existing is not None and (
                int(existing["app_user_id"]) != int(app_user_id)
                or str(existing["operation_name"]) != cleaned_operation
            ):
                raise PermissionError(
                    "mutation identity is already owned by another operation"
                )
            encoded_postcondition = (
                mutation_postcondition_json(postcondition)
                if postcondition is not None
                else ""
            )
            if (
                existing is not None
                and str(existing["postcondition_json"])
                and encoded_postcondition
                and str(existing["postcondition_json"]) != encoded_postcondition
            ):
                raise RuntimeError("mutation postcondition cannot be replaced")
            connection.execute(
                """
                INSERT INTO anki_mutation_outcomes (
                    mutation_id,
                    app_user_id,
                    operation_name,
                    commit_state,
                    sync_state,
                    sync_job_id,
                    error_code,
                    error_type,
                    error_text,
                    postcondition_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mutation_id) DO UPDATE SET
                    commit_state = excluded.commit_state,
                    sync_state = excluded.sync_state,
                    sync_job_id = excluded.sync_job_id,
                    error_code = excluded.error_code,
                    error_type = excluded.error_type,
                    error_text = excluded.error_text,
                    postcondition_json = CASE
                        WHEN anki_mutation_outcomes.postcondition_json = ''
                        THEN excluded.postcondition_json
                        ELSE anki_mutation_outcomes.postcondition_json
                    END,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    result.identity.operation_id,
                    int(app_user_id),
                    cleaned_operation,
                    result.commit_state.value,
                    result.sync.state.value,
                    sync_job_id,
                    result.sync.error_code,
                    result.sync.error_type,
                    result.sync.error_text[:2000],
                    encoded_postcondition,
                ),
            )
            self.commit(connection)

    def arm(
        self,
        result: MutationResult,
        *,
        app_user_id: int,
        operation_name: str,
    ) -> None:
        """Persist one globally exclusive intent before the first Anki write."""

        if result.commit_state is not MutationCommitState.ARMED:
            raise ValueError("mutation intent must be armed")
        cleaned_operation = operation_name.strip()
        if not cleaned_operation:
            raise ValueError("mutation operation name is required")
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    """
                    SELECT app_user_id, operation_name, commit_state, sync_state
                    FROM anki_mutation_outcomes
                    WHERE mutation_id = ?
                    """,
                    (result.identity.operation_id,),
                ).fetchone()
                if existing is not None:
                    if (
                        int(existing["app_user_id"]) == int(app_user_id)
                        and str(existing["operation_name"]) == cleaned_operation
                        and str(existing["commit_state"])
                        == MutationCommitState.ARMED.value
                        and str(existing["sync_state"])
                        != PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value
                    ):
                        self.commit(connection)
                        return
                    if (
                        str(existing["commit_state"])
                        == MutationCommitState.COMMITTED.value
                        and str(existing["sync_state"])
                        == PostWriteSyncState.BLOCKED.value
                    ):
                        raise UnresolvedMutationFenceError(
                            "mutation identity is already blocked"
                        )
                    raise RuntimeError(
                        "mutation identity cannot be armed from its current state"
                    )
                conflict = connection.execute(
                    """
                    SELECT commit_state, sync_state, postcondition_json
                    FROM anki_mutation_outcomes
                    WHERE app_user_id = ?
                      AND mutation_id <> ?
                      AND (
                          (
                              commit_state = ?
                              AND sync_state <> ?
                          )
                          OR (
                              commit_state = ?
                              AND sync_state = ?
                          )
                          OR (
                              commit_state = ?
                              AND sync_state = ?
                              AND postcondition_json <> ''
                          )
                      )
                    LIMIT 1
                    """,
                    (
                        int(app_user_id),
                        result.identity.operation_id,
                        MutationCommitState.ARMED.value,
                        PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                        MutationCommitState.COMMITTED.value,
                        PostWriteSyncState.BLOCKED.value,
                        MutationCommitState.COMMITTED.value,
                        PostWriteSyncState.PENDING.value,
                    ),
                ).fetchone()
                if conflict is not None:
                    if (
                        str(conflict["commit_state"])
                        == MutationCommitState.COMMITTED.value
                        and str(conflict["sync_state"])
                        == PostWriteSyncState.PENDING.value
                        and str(conflict["postcondition_json"])
                    ):
                        raise PendingMutationPostconditionError(
                            "another mutation awaits postcondition verification"
                        )
                    raise UnresolvedMutationFenceError(
                        "another unresolved mutation already fences this user"
                    )
                connection.execute(
                    """
                    INSERT INTO anki_mutation_outcomes (
                        mutation_id,
                        app_user_id,
                        operation_name,
                        commit_state,
                        sync_state,
                        sync_job_id,
                        error_code,
                        error_type,
                        error_text
                    )
                    VALUES (?, ?, ?, ?, ?, '', '', '', '')
                    """,
                    (
                        result.identity.operation_id,
                        int(app_user_id),
                        cleaned_operation,
                        MutationCommitState.ARMED.value,
                        PostWriteSyncState.PENDING.value,
                    ),
                )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)

    def finalize_armed(
        self,
        result: MutationResult,
        *,
        app_user_id: int,
        operation_name: str,
        sync_job_id: str = "",
        postcondition: MutationPostcondition | None = None,
    ) -> None:
        """CAS one armed intent to its proven local completion state."""

        if result.commit_state is MutationCommitState.ARMED:
            raise ValueError("armed mutation intent requires a final state")
        cleaned_operation = operation_name.strip()
        if not cleaned_operation:
            raise ValueError("mutation operation name is required")
        encoded_postcondition = (
            mutation_postcondition_json(postcondition)
            if postcondition is not None
            else ""
        )
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    """
                    UPDATE anki_mutation_outcomes
                    SET commit_state = ?,
                        sync_state = ?,
                        sync_job_id = ?,
                        error_code = ?,
                        error_type = ?,
                        error_text = ?,
                        postcondition_json = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE mutation_id = ?
                      AND app_user_id = ?
                      AND operation_name = ?
                      AND commit_state = ?
                      AND sync_state <> ?
                    """,
                    (
                        result.commit_state.value,
                        result.sync.state.value,
                        sync_job_id,
                        result.sync.error_code,
                        result.sync.error_type,
                        result.sync.error_text[:2000],
                        encoded_postcondition,
                        result.identity.operation_id,
                        int(app_user_id),
                        cleaned_operation,
                        MutationCommitState.ARMED.value,
                        PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "mutation intent changed before it could be finalized"
                    )
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)

    def has_unresolved_for_user(self, app_user_id: int) -> bool:
        """Return whether an uncertain or blocked mutation still fences a user."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM anki_mutation_outcomes
                WHERE app_user_id = ?
                  AND (
                      (commit_state = ? AND sync_state <> ?)
                      OR (commit_state = ? AND sync_state = ?)
                  )
                LIMIT 1
                """,
                (
                    int(app_user_id),
                    MutationCommitState.ARMED.value,
                    PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                    MutationCommitState.COMMITTED.value,
                    PostWriteSyncState.BLOCKED.value,
                ),
            ).fetchone()
        return row is not None

    def has_unverified_postcondition_for_user(self, app_user_id: int) -> bool:
        """Return whether a committed mutation still awaits its persisted proof."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM anki_mutation_outcomes
                WHERE app_user_id = ?
                  AND commit_state = ?
                  AND sync_state = ?
                  AND postcondition_json <> ''
                LIMIT 1
                """,
                (
                    int(app_user_id),
                    MutationCommitState.COMMITTED.value,
                    PostWriteSyncState.PENDING.value,
                ),
            ).fetchone()
        return row is not None

    def outcome_by_id(self, mutation_id: str) -> PersistedMutationOutcome | None:
        """Return one persisted post-write outcome for diagnostics."""

        with self.connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM anki_mutation_outcomes WHERE mutation_id = ?
                """,
                (mutation_id.strip(),),
            ).fetchone()
        if row is None:
            return None
        return _outcome_from_row(row)

    def discard_blocked_for_user(
        self,
        app_user_id: int,
    ) -> tuple[PersistedMutationOutcome, ...]:
        """Mark blocked local commits discarded after server recovery succeeds."""

        return self._discard_replaced_outcomes(
            app_user_id,
            committed_sync_states=(PostWriteSyncState.BLOCKED,),
        )

    def discard_for_server_recovery(
        self,
        app_user_id: int,
        superseded_sync_job_ids: tuple[str, ...],
    ) -> tuple[PersistedMutationOutcome, ...]:
        """Terminalize only local outcomes made obsolete by server recovery."""

        cleaned_job_ids = tuple(
            sync_job_id.strip() for sync_job_id in superseded_sync_job_ids
        )
        if any(
            not sync_job_id or sync_job_id != original
            for sync_job_id, original in zip(
                cleaned_job_ids,
                superseded_sync_job_ids,
                strict=True,
            )
        ):
            raise ValueError("superseded sync job ids must be canonical")
        if len(set(cleaned_job_ids)) != len(cleaned_job_ids):
            raise ValueError("superseded sync job ids must be unique")
        # The exact IDs bind which queue entries were superseded, but collection
        # replacement makes every still-nonterminal local write for this user
        # obsolete even when its queue entry was missing or already terminal.
        return self._discard_replaced_outcomes(
            app_user_id,
            committed_sync_states=(
                PostWriteSyncState.NOT_REQUESTED,
                PostWriteSyncState.PENDING,
                PostWriteSyncState.MEDIA_PENDING,
                PostWriteSyncState.BLOCKED,
                PostWriteSyncState.REMOTE_STATE_CONFLICT,
            ),
        )

    def _discard_replaced_outcomes(
        self,
        app_user_id: int,
        *,
        committed_sync_states: tuple[PostWriteSyncState, ...],
    ) -> tuple[PersistedMutationOutcome, ...]:
        user_id = int(app_user_id)
        if not committed_sync_states:
            raise ValueError("server recovery discard states are required")
        state_placeholders = ", ".join("?" for _state in committed_sync_states)
        state_values = tuple(state.value for state in committed_sync_states)
        with self.connection() as connection:
            owns_transaction = self._transaction_connection is None
            if owns_transaction:
                connection.execute("BEGIN IMMEDIATE")
            try:
                rows = connection.execute(
                    f"""
                    SELECT mutation_id
                    FROM anki_mutation_outcomes
                    WHERE app_user_id = ?
                      AND (
                          (
                              commit_state = ?
                              AND sync_state IN ({state_placeholders})
                          )
                          OR (
                              commit_state = ?
                              AND sync_state <> ?
                          )
                      )
                    ORDER BY created_at, mutation_id
                    """,
                    (
                        user_id,
                        MutationCommitState.COMMITTED.value,
                        *state_values,
                        MutationCommitState.ARMED.value,
                        PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                    ),
                ).fetchall()
                mutation_ids = tuple(str(row["mutation_id"]) for row in rows)
                if not mutation_ids:
                    self.commit(connection)
                    return ()
                placeholders = ", ".join("?" for _mutation_id in mutation_ids)
                cursor = connection.execute(
                    f"""
                    UPDATE anki_mutation_outcomes
                    SET sync_state = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE mutation_id IN ({placeholders})
                      AND app_user_id = ?
                      AND (
                          (
                              commit_state = ?
                              AND sync_state IN ({state_placeholders})
                          )
                          OR (
                              commit_state = ?
                              AND sync_state <> ?
                          )
                      )
                    """,
                    (
                        PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                        *mutation_ids,
                        user_id,
                        MutationCommitState.COMMITTED.value,
                        *state_values,
                        MutationCommitState.ARMED.value,
                        PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY.value,
                    ),
                )
                if cursor.rowcount != len(mutation_ids):
                    raise RuntimeError(
                        "mutation outcomes changed during server recovery"
                    )
                updated_rows = connection.execute(
                    f"""
                    SELECT *
                    FROM anki_mutation_outcomes
                    WHERE mutation_id IN ({placeholders})
                    ORDER BY created_at, mutation_id
                    """,
                    mutation_ids,
                ).fetchall()
            except Exception:
                if owns_transaction:
                    connection.rollback()
                raise
            self.commit(connection)
        return tuple(_outcome_from_row(row) for row in updated_rows)


def _outcome_from_row(row: sqlite3.Row) -> PersistedMutationOutcome:
    return PersistedMutationOutcome(
        mutation_id=str(row["mutation_id"]),
        app_user_id=int(row["app_user_id"]),
        operation_name=str(row["operation_name"]),
        commit_state=str(row["commit_state"]),
        sync_state=str(row["sync_state"]),
        sync_job_id=str(row["sync_job_id"]),
        error_code=str(row["error_code"]),
        error_type=str(row["error_type"]),
        error_text=str(row["error_text"]),
        postcondition_json=str(row["postcondition_json"]),
    )
