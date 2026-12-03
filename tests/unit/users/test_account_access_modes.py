"""Tests for the immutable Anki account access-mode migration."""

from __future__ import annotations

import sqlite3
import unittest

from anki_builder_app.users.account_access_modes import add_account_access_modes


class AccountAccessModeMigrationTests(unittest.TestCase):
    def test_adds_constrained_read_write_default_to_existing_accounts(self) -> None:
        with sqlite3.connect(":memory:") as connection:
            connection.execute(
                "CREATE TABLE anki_accounts (account_id TEXT PRIMARY KEY)"
            )
            connection.execute(
                "INSERT INTO anki_accounts (account_id) VALUES ('existing')"
            )

            add_account_access_modes(connection)

            existing = connection.execute(
                "SELECT access_mode FROM anki_accounts WHERE account_id = 'existing'"
            ).fetchone()
            connection.execute(
                """
                INSERT INTO anki_accounts (account_id, access_mode)
                VALUES ('mirror', 'read_only')
                """
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO anki_accounts (account_id, access_mode)
                    VALUES ('invalid', 'write_only')
                    """
                )

        self.assertEqual(existing, ("read_write",))


if __name__ == "__main__":
    unittest.main()
