"""Tests for migration of Discord-keyed Anki sync queue jobs."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class LegacySyncQueueMigrationTests(unittest.TestCase):
    def test_jobs_migrate_to_internal_users_without_losing_retry_history(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:3]).run()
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
                connection.execute("DROP TABLE anki_user_sync_queue")
                _create_legacy_queue(connection)

            users = canonical_user_adapters(path)
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            queue_only_user = users.identities.user_for_identity("discord", "999")
            with sqlite3.connect(path) as connection:
                columns = {
                    str(row[1])
                    for row in connection.execute("PRAGMA table_info(anki_user_sync_queue)")
                }

        jobs_by_id = {job.id: job for job in jobs}
        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 4),
        )
        self.assertEqual(jobs_by_id["known-job"].app_user_id, known_app_user_id)
        self.assertEqual(jobs_by_id["known-job"].status, "pending")
        self.assertEqual(jobs_by_id["known-job"].attempts, 2)
        self.assertEqual(jobs_by_id["known-job"].max_attempts, 5)
        self.assertEqual(jobs_by_id["known-job"].error_text, "temporary failure")
        self.assertEqual(jobs_by_id["known-job"].profile_count, 3)
        self.assertEqual(jobs_by_id["known-job"].started_at, "started")
        self.assertEqual(jobs_by_id["known-job"].finished_at, "")
        self.assertIsNotNone(queue_only_user)
        self.assertEqual(jobs_by_id["queue-only-job"].app_user_id, queue_only_user.id)
        self.assertNotIn("discord_user_id", columns)
        self.assertIn("app_user_id", columns)

    def test_migration_creates_canonical_queue_when_legacy_table_is_absent(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:3]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("DROP TABLE anki_user_sync_queue")

            users = canonical_user_adapters(path)
            jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            with sqlite3.connect(path) as connection:
                columns = {
                    str(row[1])
                    for row in connection.execute("PRAGMA table_info(anki_user_sync_queue)")
                }

        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 4),
        )
        self.assertEqual(jobs, [])
        self.assertIn("app_user_id", columns)


def _create_legacy_queue(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE anki_user_sync_queue (
            id TEXT PRIMARY KEY,
            discord_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            error_text TEXT NOT NULL DEFAULT '',
            profile_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT '',
            finished_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    connection.executemany(
        """
        INSERT INTO anki_user_sync_queue (
            id, discord_user_id, status, attempts, max_attempts,
            error_text, profile_count, created_at, updated_at,
            started_at, finished_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            (
                "known-job",
                "123",
                "pending",
                2,
                5,
                "temporary failure",
                3,
                "created-1",
                "updated-1",
                "started",
                "",
            ),
            (
                "queue-only-job",
                "999",
                "failed",
                3,
                3,
                "permanent failure",
                1,
                "created-2",
                "updated-2",
                "started-2",
                "finished-2",
            ),
        ),
    )


if __name__ == "__main__":
    unittest.main()
