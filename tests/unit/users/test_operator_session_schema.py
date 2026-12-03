"""Tests for operator-session CSRF schema migration."""

from __future__ import annotations

import sqlite3
import unittest

from anki_builder_app.users.operator_session_schema import (
    add_operator_session_csrf_tokens,
    remove_operator_session_actor_identity,
)


class OperatorSessionSchemaTests(unittest.TestCase):
    def test_migration_backfills_existing_sessions_and_is_idempotent(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute(
            """
            CREATE TABLE web_operator_sessions (
                session_id TEXT PRIMARY KEY,
                actual_app_user_id INTEGER NOT NULL,
                selected_app_user_id INTEGER,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            )
            """
        )
        connection.executemany(
            """
            INSERT INTO web_operator_sessions (
                session_id, actual_app_user_id, created_at, last_seen_at
            ) VALUES (?, 1, 'created', 'seen')
            """,
            (("first",), ("second",)),
        )

        add_operator_session_csrf_tokens(connection)
        first_tokens = dict(
            connection.execute(
                "SELECT session_id, csrf_token FROM web_operator_sessions ORDER BY session_id"
            )
        )
        add_operator_session_csrf_tokens(connection)
        second_tokens = dict(
            connection.execute(
                "SELECT session_id, csrf_token FROM web_operator_sessions ORDER BY session_id"
            )
        )

        self.assertTrue(all(first_tokens.values()))
        self.assertEqual(len(set(first_tokens.values())), 2)
        self.assertEqual(second_tokens, first_tokens)
        indexes = {
            str(row[1])
            for row in connection.execute("PRAGMA index_list(web_operator_sessions)")
        }
        self.assertIn("uq_web_operator_sessions_csrf_token", indexes)

    def test_actor_identity_removal_preserves_selection_and_history(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.executescript(
            """
            CREATE TABLE web_operator_sessions (
                session_id TEXT PRIMARY KEY,
                actual_app_user_id INTEGER NOT NULL,
                selected_app_user_id INTEGER,
                csrf_token TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX uq_web_operator_sessions_csrf_token
            ON web_operator_sessions(csrf_token);
            CREATE TABLE web_operator_session_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                action TEXT NOT NULL,
                actor_app_user_id INTEGER NOT NULL,
                previous_app_user_id INTEGER NOT NULL,
                effective_app_user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO web_operator_sessions VALUES (
                'session', 1, 2, 'csrf', 'created', 'seen'
            );
            INSERT INTO web_operator_session_events VALUES (
                3, 'session', 'select', 1, 1, 2, 'event-created'
            );
            """
        )

        remove_operator_session_actor_identity(connection)

        session_columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(web_operator_sessions)")
        }
        event_columns = {
            str(row[1])
            for row in connection.execute(
                "PRAGMA table_info(web_operator_session_events)"
            )
        }
        session = connection.execute(
            "SELECT * FROM web_operator_sessions"
        ).fetchone()
        event = connection.execute(
            """
            SELECT event_id, session_id, action, previous_app_user_id,
                   effective_app_user_id, created_at
            FROM web_operator_session_events
            """
        ).fetchone()

        self.assertNotIn("actual_app_user_id", session_columns)
        self.assertNotIn("actor_app_user_id", event_columns)
        self.assertEqual(session, ("session", 2, "csrf", "created", "seen"))
        self.assertEqual(event, (3, "session", "select", 1, 2, "event-created"))


if __name__ == "__main__":
    unittest.main()
