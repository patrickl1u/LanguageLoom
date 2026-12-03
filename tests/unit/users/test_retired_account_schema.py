"""Registration retention must never migrate an existing user's data."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class RetiredAccountSchemaTests(unittest.TestCase):
    def test_upgrade_adds_empty_storage_without_rewriting_existing_bindings(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:26]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "INSERT INTO app_users(id, display_name) VALUES (1, 'Existing')"
                )
                connection.execute("""
                    INSERT INTO anki_runtimes(runtime_id, display_name, anki_connect_url)
                    VALUES ('dedicated', 'Existing', 'http://dedicated:8765')
                """)
                connection.execute("""
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, anki_runtime_id, anki_profile_name,
                        registration_status, sync_status, registration_payload_json
                    ) VALUES ('existing', 1, 'dedicated', 'Existing profile',
                              'registered', 'succeeded', '{"syncKey":"untouched"}')
                """)
                before = connection.execute("SELECT * FROM anki_accounts").fetchall()
                before_users = connection.execute("SELECT * FROM app_users").fetchall()
            result = SqliteMigrationRunner(path, USER_MIGRATIONS[:27]).run()
            self.assertEqual(result.applied_versions, (27,))
            with sqlite3.connect(path) as connection:
                self.assertEqual(
                    connection.execute("SELECT * FROM anki_accounts").fetchall(), before
                )
                self.assertEqual(
                    connection.execute("SELECT * FROM app_users").fetchall(),
                    before_users,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT * FROM retired_anki_accounts"
                    ).fetchall(),
                    [],
                )
