"""Tests for migration of browser registration session ownership."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class LegacyRegistrationMigrationTests(unittest.TestCase):
    def test_sessions_migrate_to_internal_users_without_losing_state(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:4]).run()
            with sqlite3.connect(path) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Known User')"
                )
                known_app_user_id = cursor.lastrowid
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (?, 'discord', '123')
                    """,
                    (known_app_user_id,),
                )
                connection.execute("DROP TABLE web_registration_sessions")
                connection.execute("DROP TABLE web_registration_instances")
                _create_legacy_registration_tables(connection)

            users = canonical_user_adapters(path)
            queue_only_user = users.identities.user_for_identity("discord", "999")
            with sqlite3.connect(path) as connection:
                connection.row_factory = sqlite3.Row
                rows = connection.execute(
                    "SELECT * FROM web_registration_sessions ORDER BY id"
                ).fetchall()
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(web_registration_sessions)"
                    )
                }

        sessions = {str(row["id"]): row for row in rows}
        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 5),
        )
        self.assertEqual(sessions["known-session"]["app_user_id"], known_app_user_id)
        self.assertEqual(sessions["known-session"]["web_session_id"], "browser-1")
        self.assertEqual(sessions["known-session"]["token_hash"], "known-hash")
        self.assertEqual(sessions["known-session"]["status"], "active")
        self.assertEqual(sessions["known-session"]["last_seen_at"], "seen-1")
        self.assertIsNotNone(queue_only_user)
        self.assertEqual(sessions["other-session"]["app_user_id"], queue_only_user.id)
        self.assertEqual(sessions["other-session"]["ended_at"], "ended-2")
        self.assertNotIn("user_id", columns)
        self.assertIn("app_user_id", columns)

    def test_migration_creates_registration_tables_when_legacy_storage_is_absent(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:4]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("DROP TABLE web_registration_sessions")
                connection.execute("DROP TABLE web_registration_instances")

            users = canonical_user_adapters(path)
            with sqlite3.connect(path) as connection:
                tables = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }

        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 5),
        )
        self.assertIn("web_registration_instances", tables)
        self.assertIn("web_registration_sessions", tables)


def _create_legacy_registration_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE web_registration_instances (
            id TEXT PRIMARY KEY,
            anki_connect_url TEXT NOT NULL,
            vnc_host TEXT NOT NULL,
            vnc_port INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO web_registration_instances (
            id, anki_connect_url, vnc_host, vnc_port, created_at, updated_at
        ) VALUES ('registration-1', 'http://anki:8765', 'anki-vnc', 5900, 'created', 'updated')
        """
    )
    connection.execute(
        """
        CREATE TABLE web_registration_sessions (
            id TEXT PRIMARY KEY,
            web_session_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            instance_id TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            ended_at TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(instance_id) REFERENCES web_registration_instances(id)
        )
        """
    )
    connection.executemany(
        """
        INSERT INTO web_registration_sessions (
            id, web_session_id, user_id, instance_id, token_hash,
            status, started_at, last_seen_at, ended_at
        ) VALUES (?, ?, ?, 'registration-1', ?, ?, ?, ?, ?)
        """,
        (
            (
                "known-session",
                "browser-1",
                "123",
                "known-hash",
                "active",
                "started-1",
                "seen-1",
                "",
            ),
            (
                "other-session",
                "browser-2",
                "999",
                "other-hash",
                "finished",
                "started-2",
                "seen-2",
                "ended-2",
            ),
        ),
    )


if __name__ == "__main__":
    unittest.main()
