"""SQLite-backed storage for durable application audit events."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from anki_builder_app.users.database import RuntimeDatabase

from .audit import AuditContext, AuditOutcome


class SqliteAuditEventStore:
    """Persist audit events in the canonical runtime database."""

    def __init__(
        self,
        database: RuntimeDatabase,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        self.database = database
        self._transaction_connection = connection

    def record(
        self,
        event_type: str,
        *,
        context: AuditContext,
        outcome: AuditOutcome = "succeeded",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        operation_id = context.operation_id.strip()
        cleaned_event_type = event_type.strip()
        if not operation_id:
            raise ValueError("audit operation id is required")
        if not cleaned_event_type:
            raise ValueError("audit event type is required")
        if outcome not in {"succeeded", "failed"}:
            raise ValueError(f"unsupported audit outcome: {outcome}")
        details_json = json.dumps(
            _json_safe(dict(details or {})),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        connection = self._transaction_connection or self.database.connect()
        owns_connection = self._transaction_connection is None
        try:
            connection.execute(
                """
                INSERT INTO audit_events (
                    operation_id, event_type, outcome, actor_user_id,
                    subject_user_id, profile_id, guild_id, channel_id,
                    details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    operation_id,
                    cleaned_event_type,
                    outcome,
                    context.actor_user_id,
                    context.subject_user_id,
                    context.profile_id.strip(),
                    context.guild_id,
                    context.channel_id,
                    details_json,
                ),
            )
            if owns_connection:
                connection.commit()
        finally:
            if owns_connection:
                connection.close()


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)
