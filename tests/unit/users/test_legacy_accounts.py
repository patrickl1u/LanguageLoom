"""Tests for migration of legacy registered Anki accounts."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class LegacyAccountMigrationTests(unittest.TestCase):
    def test_registered_account_payload_migrates_for_account_only_user(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:2]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("ALTER TABLE anki_accounts DROP COLUMN display_label")
            _create_legacy_account(path, discord_user_id=987)

            users = canonical_user_adapters(path)
            app_user = users.identities.user_for_identity("discord", "987")
            account = users.accounts.account_for_user(app_user.id)

        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 3),
        )
        self.assertEqual(account.display_label, "Legacy Account")
        self.assertEqual(account.registration_status, "registered")
        self.assertEqual(account.sync_status, "failed")
        self.assertEqual(account.last_sync_error, "network down")
        self.assertEqual(account.registration_payload, {"hostNum": 2, "syncKey": "secret"})

    def test_registration_migration_preserves_existing_account_id_and_endpoint(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:2]).run()
            with sqlite3.connect(path) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Profile User')"
                )
                app_user_id = cursor.lastrowid
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (?, 'discord', '654')
                    """,
                    (app_user_id,),
                )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, anki_connect_url
                    ) VALUES ('profile-account', ?, 'http://profile-anki:8765')
                    """,
                    (app_user_id,),
                )
            _create_legacy_account(path, discord_user_id=654)

            users = canonical_user_adapters(path)
            account = users.accounts.account_for_user(int(app_user_id))
            runtime = users.runtimes.runtime_by_id(account.anki_runtime_id)

        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 3),
        )
        self.assertEqual(account.account_id, "profile-account")
        self.assertEqual(runtime.anki_connect_url, "http://profile-anki:8765")
        self.assertEqual(account.registration_status, "registered")
        self.assertEqual(account.registration_payload, {"hostNum": 2, "syncKey": "secret"})


def _create_legacy_account(path: Path, *, discord_user_id: int) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE registered_anki_accounts (
                discord_user_id TEXT PRIMARY KEY,
                display_label TEXT NOT NULL DEFAULT '',
                sync_state_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_sync_at TEXT NOT NULL DEFAULT '',
                last_sync_status TEXT NOT NULL DEFAULT '',
                last_sync_error TEXT NOT NULL DEFAULT ''
            )
            """
        )
        connection.execute(
            """
            INSERT INTO registered_anki_accounts (
                discord_user_id, display_label, sync_state_json, status,
                created_at, updated_at, last_sync_at,
                last_sync_status, last_sync_error
            ) VALUES (?, 'Legacy Account', '{"hostNum":2,"syncKey":"secret"}',
                      'active', 'created', 'updated', 'synced', 'failed', 'network down')
            """,
            (str(int(discord_user_id)),),
        )


if __name__ == "__main__":
    unittest.main()
