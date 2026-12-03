"""Tests for validated retirement of legacy web projection tables."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class LegacyWebProjectionRetirementTests(unittest.TestCase):
    def test_retirement_aborts_without_dropping_unmigrated_projection_data(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:5]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE web_app_users (user_id TEXT PRIMARY KEY)"
                )
                connection.execute("INSERT INTO web_app_users VALUES ('999')")
                connection.execute(
                    """
                    CREATE TABLE web_study_targets (
                        target_id TEXT PRIMARY KEY,
                        profile_id TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO web_study_targets VALUES ('missing-target', 'missing-profile')"
                )

            with self.assertRaisesRegex(
                RuntimeError,
                r"users=\['999'\].*targets=\['missing-profile'\]",
            ):
                canonical_user_adapters(path)

            with sqlite3.connect(path) as connection:
                tables = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }

        self.assertIn("web_app_users", tables)
        self.assertIn("web_study_targets", tables)


if __name__ == "__main__":
    unittest.main()
