"""Read persisted audit events for test assertions only."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_MAX_EVENTS = 1_000


@dataclass(frozen=True, slots=True)
class PersistedAuditEvent:
    """Typed snapshot of one row in the canonical audit event table."""

    id: int
    operation_id: str
    event_type: str
    outcome: str
    actor_user_id: int | None
    subject_user_id: int | None
    profile_id: str
    guild_id: int | None
    channel_id: int | None
    details: dict[str, Any]
    created_at: str


def read_persisted_audit_events(
    database_path: Path,
    *,
    operation_id: str | None = None,
    event_type: str | None = None,
    limit: int = 100,
) -> tuple[PersistedAuditEvent, ...]:
    """Return a bounded, chronological snapshot of matching audit rows."""

    conditions: list[str] = []
    parameters: list[object] = []
    if operation_id is not None:
        conditions.append("operation_id = ?")
        parameters.append(operation_id.strip())
    if event_type is not None:
        conditions.append("event_type = ?")
        parameters.append(event_type.strip())
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    bounded_limit = min(_MAX_EVENTS, max(1, int(limit)))
    parameters.append(bounded_limit)

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            f"""
            SELECT * FROM (
                SELECT * FROM audit_events
                {where}
                ORDER BY id DESC
                LIMIT ?
            )
            ORDER BY id
            """,
            parameters,
        ).fetchall()
    finally:
        connection.close()
    return tuple(_snapshot(row) for row in rows)


def _snapshot(row: sqlite3.Row) -> PersistedAuditEvent:
    details = json.loads(str(row["details_json"]))
    if not isinstance(details, dict):
        raise AssertionError("persisted audit details must be a JSON object")
    return PersistedAuditEvent(
        id=int(row["id"]),
        operation_id=str(row["operation_id"]),
        event_type=str(row["event_type"]),
        outcome=str(row["outcome"]),
        actor_user_id=_optional_int(row["actor_user_id"]),
        subject_user_id=_optional_int(row["subject_user_id"]),
        profile_id=str(row["profile_id"]),
        guild_id=_optional_int(row["guild_id"]),
        channel_id=_optional_int(row["channel_id"]),
        details=details,
        created_at=str(row["created_at"]),
    )


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)
