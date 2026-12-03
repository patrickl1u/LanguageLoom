"""Tests for durable Anki sync queue work-kind migration."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class SyncQueueWorkKindMigrationTests(unittest.TestCase):
    def test_migration_refuses_a_concurrent_duplicate_reconciliation(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:18]).run()
            with sqlite3.connect(path) as connection:
                user_id = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Race User')"
                ).lastrowid
                connection.executemany(
                    """
                    INSERT INTO anki_user_sync_queue (
                        id, app_user_id, status, attempts, max_attempts,
                        error_text, profile_count, created_at, updated_at
                    ) VALUES (?, ?, 'pending', 0, 3, '', 0, ?, ?)
                    """,
                    (
                        ("survivor", user_id, "created-1", "updated-1"),
                        ("duplicate", user_id, "created-2", "updated-2"),
                    ),
                )
                connection.execute(
                    """
                    CREATE TRIGGER delete_duplicate_during_reconciliation
                    BEFORE UPDATE OF status ON anki_user_sync_queue
                    WHEN NEW.status = 'superseded'
                    BEGIN
                        DELETE FROM anki_user_sync_queue WHERE id = OLD.id;
                    END
                    """
                )

            with self.assertRaisesRegex(
                RuntimeError,
                "changed during migration reconciliation",
            ):
                SqliteMigrationRunner(path, USER_MIGRATIONS[:19]).run()

            with sqlite3.connect(path) as connection:
                persisted = connection.execute(
                    "SELECT id, status FROM anki_user_sync_queue ORDER BY id"
                ).fetchall()

        self.assertEqual(
            persisted,
            [("duplicate", "pending"), ("survivor", "pending")],
        )


if __name__ == "__main__":
    unittest.main()
