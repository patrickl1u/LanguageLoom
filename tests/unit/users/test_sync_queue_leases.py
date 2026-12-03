"""Tests for durable sync queue lease migration."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS
from anki_builder_app.users.sync_queue_leases import LEASE_EXPIRED_ERROR


class SyncQueueLeaseMigrationTests(unittest.TestCase):
    def test_running_jobs_are_recovered_using_their_attempt_budget(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:9]).run()
            with sqlite3.connect(path) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Lease User')"
                )
                app_user_id = int(cursor.lastrowid)
                connection.executemany(
                    """
                    INSERT INTO anki_user_sync_queue (
                        id, app_user_id, status, attempts, max_attempts,
                        error_text, profile_count, created_at, updated_at,
                        started_at, finished_at
                    ) VALUES (?, ?, 'running', ?, ?, '', 1, ?, ?, ?, '')
                    """,
                    (
                        (
                            "retryable",
                            app_user_id,
                            1,
                            2,
                            "2026-01-01T00:00:00+00:00",
                            "2026-01-01T00:00:00+00:00",
                            "2026-01-01T00:00:00+00:00",
                        ),
                        (
                            "exhausted",
                            app_user_id,
                            2,
                            2,
                            "2026-01-01T00:00:00+00:00",
                            "2026-01-01T00:00:00+00:00",
                            "2026-01-01T00:00:00+00:00",
                        ),
                    ),
                )

            users = canonical_user_adapters(path)
            jobs = {
                job.id: job
                for job in SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()
            }
            with sqlite3.connect(path) as connection:
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(anki_user_sync_queue)"
                    )
                }

        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 10),
        )
        self.assertEqual(jobs["retryable"].status, "pending")
        self.assertEqual(jobs["retryable"].error_text, LEASE_EXPIRED_ERROR)
        self.assertEqual(jobs["retryable"].finished_at, "")
        self.assertEqual(jobs["exhausted"].status, "failed")
        self.assertEqual(jobs["exhausted"].error_text, LEASE_EXPIRED_ERROR)
        self.assertTrue(jobs["exhausted"].finished_at)
        self.assertIn("lease_token", columns)
        self.assertIn("lease_expires_at", columns)


if __name__ == "__main__":
    unittest.main()
