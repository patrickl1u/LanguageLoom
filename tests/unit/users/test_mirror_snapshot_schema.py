"""Tests for the immutable Anki mirror-snapshot migration."""

from __future__ import annotations

import sqlite3
import unittest

from anki_builder_app.users.mirror_snapshot_schema import (
    create_mirror_snapshot_schema,
)


class MirrorSnapshotSchemaMigrationTests(unittest.TestCase):
    def test_creates_account_owned_non_negative_inventory(self) -> None:
        with sqlite3.connect(":memory:") as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(
                "CREATE TABLE anki_accounts (account_id TEXT PRIMARY KEY)"
            )
            connection.execute(
                "INSERT INTO anki_accounts (account_id) VALUES ('account-1')"
            )

            create_mirror_snapshot_schema(connection)

            connection.execute(
                """
                INSERT INTO anki_mirror_snapshots (
                    account_id, note_count, card_count, media_file_count
                ) VALUES ('account-1', 11, 12, 13)
                """
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO anki_mirror_snapshots (
                        account_id, note_count, card_count, media_file_count
                    ) VALUES ('missing', 0, 0, 0)
                    """
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    UPDATE anki_mirror_snapshots
                    SET note_count = -1
                    WHERE account_id = 'account-1'
                    """
                )

            row = connection.execute(
                """
                SELECT note_count, card_count, media_file_count
                FROM anki_mirror_snapshots
                WHERE account_id = 'account-1'
                """
            ).fetchone()

        self.assertEqual(row, (11, 12, 13))


if __name__ == "__main__":
    unittest.main()
