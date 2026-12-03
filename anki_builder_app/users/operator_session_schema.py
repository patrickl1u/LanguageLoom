"""Canonical schema creation for web operator sessions and audit events."""

from __future__ import annotations

import secrets
import sqlite3

from anki_builder_app.persistence.sqlite import ensure_sqlite_column


def create_operator_session_schema(connection: sqlite3.Connection) -> None:
    """Create server-side acting-user session and immutable audit storage."""

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS web_operator_sessions (
            session_id TEXT PRIMARY KEY,
            selected_app_user_id INTEGER,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(selected_app_user_id) REFERENCES app_users(id) ON DELETE SET NULL
        )
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_web_operator_sessions_csrf_token
        ON web_operator_sessions(csrf_token)
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS web_operator_session_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            action TEXT NOT NULL,
            previous_app_user_id INTEGER,
            effective_app_user_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_web_operator_session_events_session
        ON web_operator_session_events(session_id, event_id)
        """
    )


def remove_operator_session_actor_identity(connection: sqlite3.Connection) -> None:
    """Remove the fabricated application-user identity from browser sessions."""

    connection.execute("DROP INDEX IF EXISTS uq_web_operator_sessions_csrf_token")
    connection.execute(
        "ALTER TABLE web_operator_sessions RENAME TO web_operator_sessions_legacy"
    )
    connection.execute(
        "ALTER TABLE web_operator_session_events "
        "RENAME TO web_operator_session_events_legacy"
    )
    create_operator_session_schema(connection)
    connection.execute(
        """
        INSERT INTO web_operator_sessions (
            session_id, selected_app_user_id, csrf_token, created_at, last_seen_at
        )
        SELECT session_id, selected_app_user_id, csrf_token, created_at, last_seen_at
        FROM web_operator_sessions_legacy
        """
    )
    connection.execute(
        """
        INSERT INTO web_operator_session_events (
            event_id, session_id, action, previous_app_user_id,
            effective_app_user_id, created_at
        )
        SELECT event_id, session_id, action, previous_app_user_id,
               effective_app_user_id, created_at
        FROM web_operator_session_events_legacy
        """
    )
    connection.execute("DROP TABLE web_operator_session_events_legacy")
    connection.execute("DROP TABLE web_operator_sessions_legacy")


def add_operator_session_csrf_tokens(connection: sqlite3.Connection) -> None:
    """Add synchronizer tokens to operator sessions created by migration 7."""

    ensure_sqlite_column(
        connection,
        "web_operator_sessions",
        "csrf_token",
        "TEXT NOT NULL DEFAULT ''",
    )
    session_ids = connection.execute(
        "SELECT session_id FROM web_operator_sessions WHERE csrf_token = ''"
    ).fetchall()
    for row in session_ids:
        connection.execute(
            "UPDATE web_operator_sessions SET csrf_token = ? WHERE session_id = ?",
            (secrets.token_urlsafe(32), str(row[0])),
        )
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_web_operator_sessions_csrf_token
        ON web_operator_sessions(csrf_token)
        """
    )
