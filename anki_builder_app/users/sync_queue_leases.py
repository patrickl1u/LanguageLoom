"""Lease migration for durable Anki user sync queue claims."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import sqlite_table_columns


SYNC_QUEUE_TABLE = "anki_user_sync_queue"
LEASE_EXPIRED_ERROR = "worker lease expired"


def add_sync_queue_leases(connection: sqlite3.Connection) -> None:
    """Add claim leases and recover work abandoned before lease support."""

    columns = sqlite_table_columns(connection, SYNC_QUEUE_TABLE)
    if "lease_token" not in columns:
        connection.execute(
            f"ALTER TABLE {SYNC_QUEUE_TABLE} "
            "ADD COLUMN lease_token TEXT NOT NULL DEFAULT ''"
        )
    if "lease_expires_at" not in columns:
        connection.execute(
            f"ALTER TABLE {SYNC_QUEUE_TABLE} "
            "ADD COLUMN lease_expires_at TEXT NOT NULL DEFAULT ''"
        )
    now = connection.execute(
        "SELECT strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')"
    ).fetchone()[0]
    connection.execute(
        f"""
        UPDATE {SYNC_QUEUE_TABLE}
        SET status = CASE
                WHEN attempts >= max_attempts THEN 'failed'
                ELSE 'pending'
            END,
            error_text = ?,
            updated_at = ?,
            finished_at = CASE
                WHEN attempts >= max_attempts THEN ?
                ELSE ''
            END,
            lease_token = '',
            lease_expires_at = ''
        WHERE status = 'running'
        """,
        (LEASE_EXPIRED_ERROR, now, now),
    )
