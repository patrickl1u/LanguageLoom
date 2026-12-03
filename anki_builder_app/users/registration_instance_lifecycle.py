"""Durable lifecycle state for shared Anki registration instances."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import sqlite_table_columns


REGISTRATION_INSTANCE_TABLE = "web_registration_instances"


def add_registration_instance_lifecycle(connection: sqlite3.Connection) -> None:
    """Quarantine registration instances until their local state is reset."""

    columns = sqlite_table_columns(connection, REGISTRATION_INSTANCE_TABLE)
    additions = (
        ("lifecycle_status", "TEXT NOT NULL DEFAULT 'cleanup_required'"),
        ("reserved_session_id", "TEXT NOT NULL DEFAULT ''"),
        ("cleanup_claim_token", "TEXT NOT NULL DEFAULT ''"),
        ("cleanup_claimed_at", "TEXT NOT NULL DEFAULT ''"),
        ("cleanup_error", "TEXT NOT NULL DEFAULT ''"),
    )
    for name, definition in additions:
        if name not in columns:
            connection.execute(
                f"ALTER TABLE {REGISTRATION_INSTANCE_TABLE} "
                f"ADD COLUMN {name} {definition}"
            )

    connection.execute(
        f"""
        UPDATE {REGISTRATION_INSTANCE_TABLE}
        SET lifecycle_status = 'cleanup_required',
            cleanup_error = 'initial lifecycle cleanup required'
        """
    )
    connection.execute(
        f"""
        UPDATE {REGISTRATION_INSTANCE_TABLE}
        SET lifecycle_status = 'reserved',
            cleanup_error = '',
            reserved_session_id = COALESCE(
                (
                    SELECT s.id
                    FROM web_registration_sessions s
                    WHERE s.instance_id = {REGISTRATION_INSTANCE_TABLE}.id
                      AND s.status = 'active'
                    ORDER BY s.started_at DESC
                    LIMIT 1
                ),
                ''
            )
        WHERE EXISTS (
            SELECT 1
            FROM web_registration_sessions s
            WHERE s.instance_id = {REGISTRATION_INSTANCE_TABLE}.id
              AND s.status = 'active'
        )
        """
    )
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_web_registration_instances_lifecycle
        ON {REGISTRATION_INSTANCE_TABLE}(lifecycle_status, id)
        """
    )
