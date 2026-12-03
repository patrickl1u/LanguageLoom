"""Tests for the durable mutation-postcondition migration."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.mutation_postcondition_schema import (
    MUTATION_POSTCONDITION_JOB_INDEX,
)
from anki_builder_app.users.schema import USER_MIGRATIONS


class MutationPostconditionSchemaTests(unittest.TestCase):
    def test_upgrade_from_v22_preserves_rows_and_adds_job_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:22]).run()
            with sqlite3.connect(path) as connection:
                user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Proof User')"
                    ).lastrowid
                )
                connection.execute(
                    """
                    INSERT INTO anki_mutation_outcomes (
                        mutation_id, app_user_id, operation_name,
                        commit_state, sync_state, sync_job_id
                    ) VALUES ('mutation', ?, 'addcards', 'committed', 'pending', 'job')
                    """,
                    (user_id,),
                )

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                row = connection.execute(
                    """
                    SELECT mutation_id, postcondition_json
                    FROM anki_mutation_outcomes
                    """
                ).fetchone()
                index = connection.execute(
                    """
                    SELECT 1 FROM sqlite_master
                    WHERE type = 'index' AND name = ?
                    """,
                    (MUTATION_POSTCONDITION_JOB_INDEX,),
                ).fetchone()

        self.assertEqual(result.applied_versions, tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 23))
        self.assertEqual(row, ("mutation", ""))
        self.assertEqual(index, (1,))


if __name__ == "__main__":
    unittest.main()
