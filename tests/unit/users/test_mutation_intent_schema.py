"""Tests for the globally exclusive Anki mutation-intent migration."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.mutation_intent_schema import MUTATION_INTENT_INDEX
from anki_builder_app.users.schema import USER_MIGRATIONS


class MutationIntentSchemaTests(unittest.TestCase):
    def test_upgrade_from_v21_adds_exclusive_armed_intent_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:21]).run()
            with sqlite3.connect(path) as connection:
                user_id = _insert_user(connection)
                _insert_armed(connection, user_id, "first-intent")
                before = _index_exists(connection, MUTATION_INTENT_INDEX)

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                after = _index_exists(connection, MUTATION_INTENT_INDEX)
                with self.assertRaises(sqlite3.IntegrityError):
                    _insert_armed(connection, user_id, "second-intent")

        self.assertFalse(before)
        self.assertEqual(result.applied_versions, tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 22))
        self.assertTrue(after)

    def test_upgrade_refuses_duplicate_legacy_armed_intents_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:21]).run()
            with sqlite3.connect(path) as connection:
                user_id = _insert_user(connection)
                _insert_armed(connection, user_id, "first-intent")
                _insert_armed(connection, user_id, "second-intent")

            with self.assertRaisesRegex(
                RuntimeError,
                "multiple unresolved armed mutations",
            ):
                SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                migration = connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = 22"
                ).fetchone()
                count = connection.execute(
                    "SELECT COUNT(*) FROM anki_mutation_outcomes"
                ).fetchone()[0]
                index_exists = _index_exists(connection, MUTATION_INTENT_INDEX)

        self.assertIsNone(migration)
        self.assertEqual(count, 2)
        self.assertFalse(index_exists)


def _insert_user(connection: sqlite3.Connection) -> int:
    cursor = connection.execute(
        "INSERT INTO app_users (display_name) VALUES ('Mutation User')"
    )
    return int(cursor.lastrowid)


def _insert_armed(
    connection: sqlite3.Connection,
    app_user_id: int,
    mutation_id: str,
) -> None:
    connection.execute(
        """
        INSERT INTO anki_mutation_outcomes (
            mutation_id,
            app_user_id,
            operation_name,
            commit_state,
            sync_state
        )
        VALUES (?, ?, 'test_mutation', 'armed', 'pending')
        """,
        (mutation_id, app_user_id),
    )


def _index_exists(connection: sqlite3.Connection, index_name: str) -> bool:
    return (
        connection.execute(
            """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'index' AND name = ?
            """,
            (index_name,),
        ).fetchone()
        is not None
    )


if __name__ == "__main__":
    unittest.main()
