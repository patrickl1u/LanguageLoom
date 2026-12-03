"""Canonical audit-event schema owned by the runtime user database."""

from __future__ import annotations

import sqlite3


def create_audit_event_schema(connection: sqlite3.Connection) -> None:
    """Create durable structured audit-event storage."""

    connection.executescript(
        """
        CREATE TABLE audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operation_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            outcome TEXT NOT NULL
                CHECK (outcome IN ('succeeded', 'failed')),
            actor_user_id INTEGER,
            subject_user_id INTEGER,
            profile_id TEXT NOT NULL DEFAULT '',
            guild_id INTEGER,
            channel_id INTEGER,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX idx_audit_events_operation
        ON audit_events(operation_id, id);

        CREATE INDEX idx_audit_events_actor
        ON audit_events(actor_user_id, created_at);

        CREATE INDEX idx_audit_events_subject
        ON audit_events(subject_user_id, created_at);
        """
    )
