"""Migration of browser registration sessions to canonical user ownership."""

from __future__ import annotations

import sqlite3

from anki_builder_app.persistence.sqlite import (
    sqlite_table_columns,
    sqlite_table_exists,
)

from .legacy_identity import ensure_discord_user


INSTANCE_TABLE = "web_registration_instances"
SESSION_TABLE = "web_registration_sessions"


def migrate_legacy_registration_sessions(connection: sqlite3.Connection) -> None:
    """Create canonical registration storage or migrate legacy session owners."""

    connection.row_factory = sqlite3.Row
    if not sqlite_table_exists(connection, INSTANCE_TABLE):
        _create_instance_table(connection)
    if not sqlite_table_exists(connection, SESSION_TABLE):
        _create_session_table(connection, SESSION_TABLE)
        _create_active_index(connection)
        return
    if "app_user_id" in sqlite_table_columns(connection, SESSION_TABLE):
        _create_active_index(connection)
        return

    migrated_table = f"{SESSION_TABLE}_migration_5"
    _create_session_table(connection, migrated_table)
    for row in connection.execute(f"SELECT * FROM {SESSION_TABLE} ORDER BY started_at, id"):
        subject = str(int(str(row["user_id"])))
        app_user_id = ensure_discord_user(connection, subject)
        connection.execute(
            f"""
            INSERT INTO {migrated_table} (
                id, web_session_id, app_user_id, instance_id, token_hash,
                status, started_at, last_seen_at, ended_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["id"]),
                str(row["web_session_id"]),
                app_user_id,
                str(row["instance_id"]),
                str(row["token_hash"]),
                str(row["status"]),
                str(row["started_at"]),
                str(row["last_seen_at"]),
                str(row["ended_at"] or ""),
            ),
        )
    connection.execute(f"DROP TABLE {SESSION_TABLE}")
    connection.execute(f"ALTER TABLE {migrated_table} RENAME TO {SESSION_TABLE}")
    _create_active_index(connection)


def _create_instance_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE TABLE {INSTANCE_TABLE} (
            id TEXT PRIMARY KEY,
            anki_connect_url TEXT NOT NULL,
            vnc_host TEXT NOT NULL,
            vnc_port INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _create_session_table(connection: sqlite3.Connection, table: str) -> None:
    connection.execute(
        f"""
        CREATE TABLE {table} (
            id TEXT PRIMARY KEY,
            web_session_id TEXT NOT NULL,
            app_user_id INTEGER NOT NULL,
            instance_id TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ended_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(app_user_id) REFERENCES app_users(id) ON DELETE CASCADE,
            FOREIGN KEY(instance_id) REFERENCES {INSTANCE_TABLE}(id)
        )
        """
    )


def _create_active_index(connection: sqlite3.Connection) -> None:
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_{SESSION_TABLE}_active
        ON {SESSION_TABLE}(status, instance_id, started_at)
        """
    )
