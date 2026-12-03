"""Migration of Discord-keyed sync queue jobs to canonical user ownership."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import (
    sqlite_table_columns,
    sqlite_table_exists,
)

from .legacy_identity import ensure_discord_user


SYNC_QUEUE_TABLE = "anki_user_sync_queue"


def migrate_legacy_sync_queue(connection: sqlite3.Connection) -> None:
    """Create the canonical queue or migrate every legacy queue job in place."""

    connection.row_factory = sqlite3.Row
    if not sqlite_table_exists(connection, SYNC_QUEUE_TABLE):
        _create_queue_table(connection, SYNC_QUEUE_TABLE)
        _create_ready_index(connection)
        return
    columns = sqlite_table_columns(connection, SYNC_QUEUE_TABLE)
    if "app_user_id" in columns:
        _create_ready_index(connection)
        return

    migrated_table = f"{SYNC_QUEUE_TABLE}_migration_4"
    _create_queue_table(connection, migrated_table)
    for row in connection.execute(f"SELECT * FROM {SYNC_QUEUE_TABLE} ORDER BY created_at, id"):
        subject = str(int(str(row["discord_user_id"])))
        app_user_id = ensure_discord_user(connection, subject)
        connection.execute(
            f"""
            INSERT INTO {migrated_table} (
                id, app_user_id, status, attempts, max_attempts,
                error_text, profile_count, created_at, updated_at,
                started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["id"]),
                app_user_id,
                str(row["status"]),
                int(row["attempts"]),
                int(row["max_attempts"]),
                str(row["error_text"] or ""),
                int(row["profile_count"]),
                str(row["created_at"]),
                str(row["updated_at"]),
                str(row["started_at"] or ""),
                str(row["finished_at"] or ""),
            ),
        )
    connection.execute(f"DROP TABLE {SYNC_QUEUE_TABLE}")
    connection.execute(f"ALTER TABLE {migrated_table} RENAME TO {SYNC_QUEUE_TABLE}")
    _create_ready_index(connection)


def _create_queue_table(connection: sqlite3.Connection, table: str) -> None:
    connection.execute(
        f"""
        CREATE TABLE {table} (
            id TEXT PRIMARY KEY,
            app_user_id INTEGER NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            error_text TEXT NOT NULL DEFAULT '',
            profile_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE
        )
        """
    )


def _create_ready_index(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{SYNC_QUEUE_TABLE}_ready
        ON {SYNC_QUEUE_TABLE}(status, created_at)
        """
    )
