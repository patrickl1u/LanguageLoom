"""Durable phase journal for compensatable Auto-Split family writes."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.sqlite_base import SqliteRepository


_OPERATION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{12,200}\Z")
_FAILURE_TYPE_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}\Z")
_MAX_PAYLOAD_BYTES = 256 * 1024


class AutoSplitMutationEntrypoint(StrEnum):
    SELECTIVE_ADD = "selective_add"
    REBUILD = "rebuild"


class AutoSplitMutationPhase(StrEnum):
    PREPARED = "prepared"
    NOTES_CREATED = "notes_created"
    SUSPENSION_VERIFIED = "suspension_verified"
    PRESERVED_NOTE_UPDATED = "preserved_note_updated"
    COMMITTED = "committed"
    RECOVERY_REQUIRED = "recovery_required"


_ALLOWED_TRANSITIONS = {
    AutoSplitMutationPhase.PREPARED: frozenset(
        {
            AutoSplitMutationPhase.NOTES_CREATED,
            AutoSplitMutationPhase.COMMITTED,
            AutoSplitMutationPhase.RECOVERY_REQUIRED,
        }
    ),
    AutoSplitMutationPhase.NOTES_CREATED: frozenset(
        {
            AutoSplitMutationPhase.SUSPENSION_VERIFIED,
            AutoSplitMutationPhase.COMMITTED,
            AutoSplitMutationPhase.RECOVERY_REQUIRED,
        }
    ),
    AutoSplitMutationPhase.SUSPENSION_VERIFIED: frozenset(
        {
            AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED,
            AutoSplitMutationPhase.COMMITTED,
            AutoSplitMutationPhase.RECOVERY_REQUIRED,
        }
    ),
    AutoSplitMutationPhase.PRESERVED_NOTE_UPDATED: frozenset(
        {
            AutoSplitMutationPhase.COMMITTED,
            AutoSplitMutationPhase.RECOVERY_REQUIRED,
        }
    ),
    AutoSplitMutationPhase.COMMITTED: frozenset(),
    AutoSplitMutationPhase.RECOVERY_REQUIRED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class AutoSplitMutationRecord:
    operation_id: str
    app_user_id: int
    profile_id: str
    entrypoint: AutoSplitMutationEntrypoint
    phase: AutoSplitMutationPhase
    payload: dict[str, object]
    error_code: str


class AutoSplitMutationConflictError(RuntimeError):
    """Raised when mutation ownership or expected phase changed concurrently."""


class AutoSplitMutationJournal(Protocol):
    """Durable compare-and-set port used by family persistence workflows."""

    def prepare(
        self,
        *,
        operation_id: str,
        app_user_id: int,
        profile_id: str,
        entrypoint: AutoSplitMutationEntrypoint,
        payload: dict[str, object],
    ) -> AutoSplitMutationRecord: ...

    def advance(
        self,
        operation_id: str,
        *,
        expected_phase: AutoSplitMutationPhase,
        next_phase: AutoSplitMutationPhase,
        payload: dict[str, object],
        error_code: str = "",
    ) -> AutoSplitMutationRecord: ...

    def record_by_id(self, operation_id: str) -> AutoSplitMutationRecord | None: ...

    def incomplete_for_user(
        self, app_user_id: int
    ) -> tuple[AutoSplitMutationRecord, ...]: ...

    def resolve_nonterminal_by_server_recovery(
        self,
        app_user_id: int,
    ) -> tuple[AutoSplitMutationRecord, ...]: ...


class SqliteAutoSplitMutationJournal(SqliteRepository):
    """Persist exact mutation snapshots before and after each Anki boundary."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        super().__init__(database, connection)

    def prepare(
        self,
        *,
        operation_id: str,
        app_user_id: int,
        profile_id: str,
        entrypoint: AutoSplitMutationEntrypoint,
        payload: dict[str, object],
    ) -> AutoSplitMutationRecord:
        """Create one immutable-owned journal row before the first Anki write."""

        cleaned_id = _validated_operation_id(operation_id)
        cleaned_profile = profile_id.strip()
        if type(app_user_id) is not int or app_user_id <= 0:
            raise ValueError("Auto-Split mutation user id must be positive")
        if not cleaned_profile:
            raise ValueError("Auto-Split mutation profile id is required")
        if not isinstance(entrypoint, AutoSplitMutationEntrypoint):
            raise ValueError("Auto-Split mutation entrypoint is not closed")
        encoded = _encoded_payload(payload)
        with self.connection() as connection:
            try:
                connection.execute(
                    """
                    INSERT INTO auto_split_family_mutations (
                        operation_id, app_user_id, profile_id, entrypoint,
                        phase, payload_json
                    ) VALUES (?, ?, ?, ?, 'prepared', ?)
                    """,
                    (
                        cleaned_id,
                        app_user_id,
                        cleaned_profile,
                        entrypoint.value,
                        encoded,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise AutoSplitMutationConflictError(
                    "Auto-Split mutation operation already exists or another "
                    "family mutation requires completion"
                ) from error
            record = _required_record_from_connection(connection, cleaned_id)
            self.commit(connection)
        return record

    def advance(
        self,
        operation_id: str,
        *,
        expected_phase: AutoSplitMutationPhase,
        next_phase: AutoSplitMutationPhase,
        payload: dict[str, object],
        error_code: str = "",
    ) -> AutoSplitMutationRecord:
        """Compare-and-set one phase and replace its complete recovery snapshot."""

        cleaned_id = _validated_operation_id(operation_id)
        if not isinstance(expected_phase, AutoSplitMutationPhase) or not isinstance(
            next_phase, AutoSplitMutationPhase
        ):
            raise ValueError("Auto-Split mutation phase is not closed")
        if next_phase not in _ALLOWED_TRANSITIONS[expected_phase]:
            raise ValueError("Auto-Split mutation phase transition is invalid")
        cleaned_error = error_code.strip()
        if next_phase is AutoSplitMutationPhase.RECOVERY_REQUIRED:
            if not cleaned_error:
                raise ValueError("recovery-required mutations need a fixed error code")
        elif cleaned_error:
            raise ValueError("only recovery-required mutations may store an error code")
        if next_phase is AutoSplitMutationPhase.COMMITTED:
            _validate_terminal_payload(payload)
        encoded = _encoded_payload(payload)
        with self.connection() as connection:
            cursor = connection.execute(
                """
                UPDATE auto_split_family_mutations
                SET phase = ?, payload_json = ?, error_code = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE operation_id = ? AND phase = ?
                """,
                (
                    next_phase.value,
                    encoded,
                    cleaned_error,
                    cleaned_id,
                    expected_phase.value,
                ),
            )
            if cursor.rowcount != 1:
                raise AutoSplitMutationConflictError(
                    "Auto-Split mutation phase changed concurrently"
                )
            record = _required_record_from_connection(connection, cleaned_id)
            self.commit(connection)
        return record

    def record_by_id(self, operation_id: str) -> AutoSplitMutationRecord | None:
        """Return one durable operation for diagnostics or recovery."""

        cleaned_id = _validated_operation_id(operation_id)
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM auto_split_family_mutations WHERE operation_id = ?",
                (cleaned_id,),
            ).fetchone()
        return _record_from_row(row) if row is not None else None

    def incomplete_for_user(
        self, app_user_id: int
    ) -> tuple[AutoSplitMutationRecord, ...]:
        """Return nonterminal operations in deterministic recovery order."""

        if type(app_user_id) is not int or app_user_id <= 0:
            raise ValueError("Auto-Split mutation user id must be positive")
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM auto_split_family_mutations
                WHERE app_user_id = ? AND phase <> 'committed'
                ORDER BY created_at, operation_id
                """,
                (app_user_id,),
            ).fetchall()
        return tuple(_record_from_row(row) for row in rows)

    def resolve_nonterminal_by_server_recovery(
        self,
        app_user_id: int,
    ) -> tuple[AutoSplitMutationRecord, ...]:
        """Forget recovery content after an authoritative server download.

        The immutable operation ownership columns and the prior fixed error code
        remain available for audit evidence.  Each sensitive phase snapshot is
        replaced with a bounded receipt before the row becomes terminal.
        """

        if type(app_user_id) is not int or app_user_id <= 0:
            raise ValueError("Auto-Split mutation user id must be positive")
        resolved: list[AutoSplitMutationRecord] = []
        with self.connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM auto_split_family_mutations
                WHERE app_user_id = ? AND phase <> 'committed'
                ORDER BY created_at, operation_id
                """,
                (app_user_id,),
            ).fetchall()
            for row in rows:
                prior = _record_from_row(row)
                receipt = server_recovery_auto_split_mutation_receipt(
                    recovered_from_phase=prior.phase,
                )
                cursor = connection.execute(
                    """
                    UPDATE auto_split_family_mutations
                    SET phase = 'committed', payload_json = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE operation_id = ? AND app_user_id = ? AND phase = ?
                    """,
                    (
                        _encoded_payload(receipt),
                        prior.operation_id,
                        app_user_id,
                        prior.phase.value,
                    ),
                )
                if cursor.rowcount != 1:
                    raise AutoSplitMutationConflictError(
                        "Auto-Split mutation phase changed concurrently"
                    )
                resolved.append(
                    _required_record_from_connection(
                        connection,
                        prior.operation_id,
                    )
                )
            self.commit(connection)
        return tuple(resolved)


def auto_split_operation_tag(operation_id: str) -> str:
    """Return a bounded opaque tag used to discover interrupted family writes."""

    cleaned = _validated_operation_id(operation_id)
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    return f"sense_split_operation::{digest}"


def terminal_auto_split_mutation_receipt(
    *,
    outcome: str,
    created_note_count: int,
    created_card_count: int,
    suspended_card_count: int,
    preserved_note_id: int | None = None,
    failure_type: str = "",
) -> dict[str, object]:
    """Build the content-free receipt retained after recovery data is obsolete."""

    payload: dict[str, object] = {
        "outcome": outcome,
        "created_note_count": created_note_count,
        "created_card_count": created_card_count,
        "suspended_card_count": suspended_card_count,
    }
    if preserved_note_id is not None:
        payload["preserved_note_id"] = preserved_note_id
    if failure_type:
        payload["failure_type"] = failure_type
    _validate_terminal_payload(payload)
    return payload


def server_recovery_auto_split_mutation_receipt(
    *,
    recovered_from_phase: AutoSplitMutationPhase,
) -> dict[str, object]:
    """Build the content-free receipt for a server-authoritative recovery."""

    if (
        not isinstance(recovered_from_phase, AutoSplitMutationPhase)
        or recovered_from_phase is AutoSplitMutationPhase.COMMITTED
    ):
        raise ValueError("server recovery receipt needs a nonterminal prior phase")
    payload: dict[str, object] = {
        "outcome": "discarded_by_server_recovery",
        "recovered_from_phase": recovered_from_phase.value,
    }
    _validate_terminal_payload(payload)
    return payload


def _validated_operation_id(operation_id: str) -> str:
    cleaned = operation_id.strip()
    if _OPERATION_ID_PATTERN.fullmatch(cleaned) is None:
        raise ValueError("Auto-Split mutation operation id is invalid")
    return cleaned


def _validate_terminal_payload(payload: dict[str, object]) -> None:
    if payload.get("outcome") == "discarded_by_server_recovery":
        if set(payload) != {"outcome", "recovered_from_phase"}:
            raise ValueError(
                "server-recovered Auto-Split payload is not a content-free receipt"
            )
        try:
            recovered_from_phase = AutoSplitMutationPhase(
                str(payload["recovered_from_phase"])
            )
        except ValueError as error:
            raise ValueError(
                "server-recovered Auto-Split prior phase is invalid"
            ) from error
        if recovered_from_phase is AutoSplitMutationPhase.COMMITTED:
            raise ValueError(
                "server-recovered Auto-Split prior phase must be nonterminal"
            )
        return

    required = {
        "outcome",
        "created_note_count",
        "created_card_count",
        "suspended_card_count",
    }
    allowed = required | {"preserved_note_id", "failure_type"}
    if set(payload) - allowed or not required.issubset(payload):
        raise ValueError("committed Auto-Split payload is not a content-free receipt")
    outcome = payload["outcome"]
    if outcome not in {"committed", "compensated"}:
        raise ValueError("committed Auto-Split outcome is invalid")
    for field in (
        "created_note_count",
        "created_card_count",
        "suspended_card_count",
    ):
        value = payload[field]
        if type(value) is not int or value < 0:
            raise ValueError("committed Auto-Split counts must be nonnegative integers")
    preserved_note_id = payload.get("preserved_note_id")
    if preserved_note_id is not None and (
        type(preserved_note_id) is not int or preserved_note_id <= 0
    ):
        raise ValueError("committed Auto-Split preserved note id must be positive")
    failure_type = payload.get("failure_type", "")
    if outcome == "compensated":
        if (
            type(failure_type) is not str
            or _FAILURE_TYPE_PATTERN.fullmatch(failure_type) is None
        ):
            raise ValueError("compensated Auto-Split receipt needs a failure type")
    elif failure_type:
        raise ValueError("successful Auto-Split receipt cannot retain a failure type")


def _encoded_payload(payload: dict[str, object]) -> str:
    if type(payload) is not dict:
        raise ValueError("Auto-Split mutation payload must be an object")
    try:
        encoded = json.dumps(
            payload,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as error:
        raise ValueError("Auto-Split mutation payload is not canonical JSON") from error
    if len(encoded.encode("ascii")) > _MAX_PAYLOAD_BYTES:
        raise ValueError("Auto-Split mutation payload exceeds the size bound")
    return encoded


def _record_from_row(row: sqlite3.Row) -> AutoSplitMutationRecord:
    raw_payload = json.loads(str(row["payload_json"]))
    if type(raw_payload) is not dict:
        raise ValueError("stored Auto-Split mutation payload is malformed")
    return AutoSplitMutationRecord(
        operation_id=str(row["operation_id"]),
        app_user_id=int(row["app_user_id"]),
        profile_id=str(row["profile_id"]),
        entrypoint=AutoSplitMutationEntrypoint(str(row["entrypoint"])),
        phase=AutoSplitMutationPhase(str(row["phase"])),
        payload=raw_payload,
        error_code=str(row["error_code"]),
    )


def _required_record_from_connection(
    connection: sqlite3.Connection,
    operation_id: str,
) -> AutoSplitMutationRecord:
    row = connection.execute(
        "SELECT * FROM auto_split_family_mutations WHERE operation_id = ?",
        (operation_id,),
    ).fetchone()
    if row is None:
        raise AutoSplitMutationConflictError("Auto-Split mutation row disappeared")
    return _record_from_row(row)
