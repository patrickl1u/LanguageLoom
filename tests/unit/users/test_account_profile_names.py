"""Tests for explicit physical Anki profile ownership migration."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import (
    SqliteMigrationRunner,
    connect_sqlite,
)
from anki_builder_app.users.schema import USER_MIGRATIONS


class AccountProfileNameMigrationTests(unittest.TestCase):
    def test_migration_backfills_owned_and_idle_profiles_and_enforces_identity(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:10]).run()
            with closing(connect_sqlite(path)) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                )
                app_user_id = int(cursor.lastrowid)
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (?, 'discord', '123')
                    """,
                    (app_user_id,),
                )
                connection.executemany(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label,
                        registration_status, sync_status,
                        registration_payload_json, anki_runtime_id
                    ) VALUES (?, ?, ?, 'registered', 'idle', '{}', 'primary')
                    """,
                    (
                        ("user-account", app_user_id, "Owner"),
                        ("system-primary", None, "Idle"),
                    ),
                )
                connection.commit()

            result = SqliteMigrationRunner(
                path,
                USER_MIGRATIONS[:11],
            ).run()
            with closing(connect_sqlite(path)) as connection:
                profiles = {
                    str(row["account_id"]): str(row["anki_profile_name"])
                    for row in connection.execute(
                        """
                        SELECT account_id, anki_profile_name
                        FROM anki_accounts
                        """
                    )
                }
                with self.assertRaisesRegex(
                    sqlite3.IntegrityError,
                    "anki_profile_name is required",
                ):
                    connection.execute(
                        """
                        INSERT INTO anki_accounts (
                            account_id, display_label, registration_status,
                            sync_status, registration_payload_json,
                            anki_runtime_id, anki_profile_name
                        ) VALUES (
                            'blank-profile', 'Blank', 'unregistered',
                            'idle', '{}', 'primary', ''
                        )
                        """
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(
                        """
                        INSERT INTO anki_accounts (
                            account_id, display_label, registration_status,
                            sync_status, registration_payload_json,
                            anki_runtime_id, anki_profile_name
                        ) VALUES (
                            'duplicate-profile', 'Duplicate', 'unregistered',
                            'idle', '{}', 'primary', 'AnkiBuilderIdle'
                        )
                        """
                    )

        self.assertEqual(result.applied_versions, (11,))
        self.assertEqual(profiles["user-account"], "AnkiBuilderUser-123")
        self.assertEqual(profiles["system-primary"], "AnkiBuilderIdle")

    def test_migration_fences_registered_accounts_until_initial_profile_sync(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:10]).run()
            with closing(connect_sqlite(path)) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                )
                app_user_id = int(cursor.lastrowid)
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (?, 'discord', '123')
                    """,
                    (app_user_id,),
                )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label,
                        registration_status, sync_status,
                        registration_payload_json, anki_runtime_id
                    ) VALUES (
                        'user-account', ?, 'Owner',
                        'registered', 'idle', '{"syncKey":"secret"}', 'primary'
                    )
                    """,
                    (app_user_id,),
                )
                connection.execute(
                    """
                    INSERT INTO study_targets (
                        target_id, app_user_id, anki_account_id, display_name,
                        source_language, target_language, language_pack_id,
                        card_template_id, deck_name, lookup_deck_name,
                        model_name, enabled, default_for_language
                    ) VALUES (
                        'japanese', ?, 'user-account', 'Japanese',
                        'en', 'ja', 'japanese', 'japanese-vocab-v1',
                        'Japanese', 'Japanese', 'Japanese JSON Vocab',
                        1, 1
                    )
                    """,
                    (app_user_id,),
                )
                connection.commit()

            SqliteMigrationRunner(path, USER_MIGRATIONS[:11]).run()
            with closing(connect_sqlite(path)) as connection:
                account = connection.execute(
                    """
                    SELECT registration_status, sync_status
                    FROM anki_accounts
                    WHERE account_id = 'user-account'
                    """
                ).fetchone()
                jobs = connection.execute(
                    """
                    SELECT app_user_id, status, attempts, max_attempts,
                           profile_count, lease_token, lease_expires_at
                    FROM anki_user_sync_queue
                    WHERE app_user_id = ?
                    """,
                    (app_user_id,),
                ).fetchall()

        self.assertEqual(account["registration_status"], "syncing")
        self.assertEqual(account["sync_status"], "pending")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["app_user_id"], app_user_id)
        self.assertEqual(jobs[0]["status"], "pending")
        self.assertEqual(jobs[0]["attempts"], 0)
        self.assertEqual(jobs[0]["max_attempts"], 3)
        self.assertEqual(jobs[0]["profile_count"], 1)
        self.assertEqual(jobs[0]["lease_token"], "")
        self.assertEqual(jobs[0]["lease_expires_at"], "")

    def test_migration_rejects_owned_account_without_discord_identity(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:10]).run()
            with closing(connect_sqlite(path)) as connection:
                cursor = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label,
                        registration_status, sync_status,
                        registration_payload_json, anki_runtime_id
                    ) VALUES (
                        'missing-identity', ?, 'Owner',
                        'registered', 'idle', '{}', 'primary'
                    )
                    """,
                    (int(cursor.lastrowid),),
                )
                connection.commit()

            with self.assertRaisesRegex(RuntimeError, "no Discord identity"):
                SqliteMigrationRunner(
                    path,
                    USER_MIGRATIONS[:11],
                ).run()


if __name__ == "__main__":
    unittest.main()
