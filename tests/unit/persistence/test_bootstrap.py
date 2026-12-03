"""Tests for explicit runtime persistence bootstrap."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.persistence.bootstrap import initialize_runtime_database
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.users import AnkiAccount, AnkiRuntime
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository
from anki_builder_app.users.identity_repository import SqliteUserIdentityRepository
from anki_builder_app.users.runtime_repository import SqliteAnkiRuntimeRepository
from anki_builder_app.users.schema import USER_MIGRATIONS


class RuntimeDatabaseBootstrapTests(unittest.TestCase):
    def test_latest_migration_preserves_main_owner_user_one_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:17]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    """
                    INSERT INTO app_users (id, display_name, status)
                    VALUES (1, 'Main Owner', 'active')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO external_identities (
                        app_user_id, provider, provider_subject
                    ) VALUES (1, 'discord', '111111111111111111')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, app_user_id, display_label,
                        registration_status, sync_status,
                        registration_payload_json, anki_runtime_id,
                        anki_profile_name
                    ) VALUES (
                        'main-account', 1, 'Main Owner', 'registered',
                        'idle', '{}', 'primary', 'User 1'
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO study_targets (
                        target_id, app_user_id, anki_account_id,
                        display_name, source_language, target_language,
                        language_pack_id, card_template_id, deck_name,
                        lookup_deck_name, model_name, enabled,
                        default_for_language
                    ) VALUES (
                        'main-chinese', 1, 'main-account', 'Chinese',
                        'en', 'zh', 'chinese', 'chinese-vocab-v1',
                        'Chinese', 'Chinese', 'Chinese JSON Vocab+++', 1, 1
                    )
                    """
                )

            with patch.dict(
                os.environ,
                {
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "ANKI_CONNECT_URL": "http://127.0.0.1:8765",
                    "ANKI_RUNTIME_ID": "primary",
                    "ANKI_IDLE_PROFILE_NAME": "AnkiBuilderIdle",
                },
                clear=True,
            ):
                database = initialize_runtime_database()

            identities = SqliteUserIdentityRepository(database)
            accounts = SqliteAnkiAccountRepository(database)
            targets = SqliteStudyTargetRepository(database)
            owner = identities.user_for_identity(
                "discord",
                "111111111111111111",
            )
            account = accounts.account_by_id("main-account")
            target = targets.target_by_id("main-chinese")

        self.assertIsNotNone(owner)
        assert owner is not None
        self.assertEqual(owner.id, 1)
        self.assertIsNotNone(account)
        assert account is not None
        self.assertEqual(account.app_user_id, owner.id)
        self.assertEqual(account.anki_profile_name, "User 1")
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.app_user_id, owner.id)
        self.assertEqual(target.anki_account_id, account.account_id)

    def test_initializes_schema_and_stable_runtime_identities(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            os.environ,
            {
                "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                "ANKI_CONNECT_URL": "http://anki:8765",
                "ANKI_RUNTIME_ID": "runtime-main",
                "ANKI_REGISTRATION_INSTANCES_JSON": json.dumps(
                    [
                        {
                            "id": "registration-1",
                            "anki_connect_url": "http://registration:8765",
                            "vnc_host": "registration",
                            "vnc_port": 5900,
                        }
                    ]
                ),
            },
            clear=True,
        ):
            database = initialize_runtime_database()
            runtimes = SqliteAnkiRuntimeRepository(database)
            primary = runtimes.runtime_by_id("runtime-main")
            registration = runtimes.runtime_by_id(
                "registration:registration-1"
            )

        self.assertEqual(
            database.path,
            Path(temp_dir) / "profiles.sqlite3",
        )
        self.assertEqual(primary.anki_connect_url, "http://anki:8765")
        self.assertEqual(
            registration.anki_connect_url,
            "http://registration:8765",
        )

    def test_additional_large_runtime_is_seeded_without_moving_primary_account(
        self,
    ) -> None:
        additional_runtimes = json.dumps(
            [
                {
                    "runtime_id": "recovery-destination",
                    "display_name": "Large Deck Anki Runtime",
                    "anki_connect_url": (
                        "http://recovery-anki.example:8765"
                    ),
                    "enabled": True,
                }
            ]
        )
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            os.environ,
            {
                "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                "ANKI_CONNECT_URL": "http://study-anki.example:8765",
                "ANKI_RUNTIME_ID": "primary",
                "ANKI_ADDITIONAL_RUNTIMES_JSON": additional_runtimes,
            },
            clear=True,
        ):
            database = initialize_runtime_database()
            repositories = canonical_user_adapters(database.path)
            user = repositories.identities.ensure_user_for_identity(
                "discord",
                "test-bootstrap-owner",
                "Bootstrap Owner",
            )
            repositories.accounts.upsert_account(
                AnkiAccount(
                    account_id="primary-account",
                    app_user_id=user.id,
                    display_label="Primary Account",
                    anki_runtime_id="primary",
                    anki_profile_name="AnkiBuilderPrimary",
                    registration_status="registered",
                    sync_status="idle",
                    last_sync_at="",
                    last_sync_error="",
                    registration_payload_json=(
                        '{"hostNum":1,"syncKey":"configured"}'
                    ),
                    created_at="",
                    updated_at="",
                )
            )

            initialize_runtime_database()
            runtimes = SqliteAnkiRuntimeRepository(database)
            accounts = SqliteAnkiAccountRepository(database)
            primary = runtimes.runtime_by_id("primary")
            destination = runtimes.runtime_by_id("recovery-destination")
            account = accounts.account_by_id("primary-account")

        self.assertIsNotNone(primary)
        assert primary is not None
        self.assertEqual(primary.anki_connect_url, "http://study-anki.example:8765")
        self.assertIsNotNone(destination)
        assert destination is not None
        self.assertTrue(destination.enabled)
        self.assertEqual(
            destination.anki_connect_url,
            "http://recovery-anki.example:8765",
        )
        self.assertIsNotNone(account)
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "primary")

    def test_claims_migration_generated_ids_without_losing_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:8]).run()
            with sqlite3.connect(path) as connection:
                connection.executemany(
                    """
                    INSERT INTO anki_accounts (
                        account_id, anki_connect_url
                    ) VALUES (?, ?)
                    """,
                    (
                        ("primary-account", "http://anki:8765"),
                        ("registration-account", "http://registration:8765"),
                    ),
                )
            with patch.dict(
                os.environ,
                {
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "ANKI_CONNECT_URL": "http://anki:8765",
                    "ANKI_RUNTIME_ID": "runtime-main",
                    "ANKI_REGISTRATION_INSTANCES_JSON": json.dumps(
                        [
                            {
                                "id": "registration-1",
                                "anki_connect_url": "http://registration:8765",
                                "vnc_host": "registration",
                                "vnc_port": 5900,
                            }
                        ]
                    ),
                },
                clear=True,
            ):
                database = initialize_runtime_database()

            accounts_repository = SqliteAnkiAccountRepository(database)
            runtimes = SqliteAnkiRuntimeRepository(database)
            accounts = {
                account.account_id: account
                for account in accounts_repository.list_accounts(
                    registered_only=False
                )
            }
            runtime_ids = {
                runtime.runtime_id
                for runtime in runtimes.list_runtimes(include_disabled=True)
            }

        self.assertEqual(
            accounts["primary-account"].anki_runtime_id,
            "runtime-main",
        )
        self.assertEqual(
            accounts["registration-account"].anki_runtime_id,
            "registration:registration-1",
        )
        self.assertFalse(
            any(re.fullmatch(r"runtime-[0-9a-f]{12}", value) for value in runtime_ids)
        )

    def test_claims_single_endpoint_legacy_primary_for_configured_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:8]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, anki_connect_url
                    ) VALUES ('primary-account', 'http://anki:8765')
                    """
                )
            with patch.dict(
                os.environ,
                {
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "ANKI_CONNECT_URL": "http://anki:8765",
                    "ANKI_RUNTIME_ID": "runtime-main",
                },
                clear=True,
            ):
                database = initialize_runtime_database()

            accounts = SqliteAnkiAccountRepository(database)
            runtimes = SqliteAnkiRuntimeRepository(database)
            account = accounts.account_by_id("primary-account")
            configured = runtimes.runtime_by_id("runtime-main")
            legacy_primary = runtimes.runtime_by_id("primary")

        self.assertIsNotNone(account)
        assert account is not None
        self.assertEqual(account.anki_runtime_id, "runtime-main")
        self.assertIsNotNone(configured)
        self.assertIsNone(legacy_primary)

    def test_upgrades_production_legacy_database_without_exposing_blank_profiles(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            _create_production_legacy_database(path)

            with patch.dict(
                os.environ,
                {
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "ANKI_CONNECT_URL": "http://127.0.0.1:8765",
                    "ANKI_RUNTIME_ID": "primary",
                    "ANKI_IDLE_PROFILE_NAME": "User 1",
                },
                clear=True,
            ):
                database = initialize_runtime_database()

            identities = SqliteUserIdentityRepository(database)
            accounts = SqliteAnkiAccountRepository(database)
            targets = SqliteStudyTargetRepository(database)
            migrated_user = identities.user_for_identity(
                "discord",
                "120000000000000101",
            )
            primary_target = targets.target_by_id("default-chinese")
            self.assertIsNotNone(primary_target)
            assert primary_target is not None
            primary_account = accounts.account_by_id(
                primary_target.anki_account_id
            )
            self.assertIsNotNone(primary_account)
            assert primary_account is not None
            self.assertIsNotNone(migrated_user)
            assert migrated_user is not None
            migrated_account = accounts.account_for_user(migrated_user.id)
            self.assertIsNotNone(migrated_account)
            assert migrated_account is not None
            with sqlite3.connect(path) as connection:
                connection.row_factory = sqlite3.Row
                pending_jobs = connection.execute(
                    """
                    SELECT status, attempts, profile_count
                    FROM anki_user_sync_queue
                    WHERE app_user_id = ? AND status = 'pending'
                    """,
                    (migrated_user.id,),
                ).fetchall()
                queue_columns = {
                    str(row["name"])
                    for row in connection.execute(
                        "PRAGMA table_info(anki_user_sync_queue)"
                    )
                }
                session_columns = {
                    str(row["name"])
                    for row in connection.execute(
                        "PRAGMA table_info(web_registration_sessions)"
                    )
                }
            backup_path = database.migration_result.backup_path
            self.assertIsNotNone(backup_path)
            assert backup_path is not None
            backup_created = backup_path.exists()

        self.assertEqual(
            database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS),
        )
        self.assertIsNotNone(database.migration_result.backup_path)
        self.assertTrue(backup_created)
        self.assertIsNone(primary_target.app_user_id)
        self.assertTrue(primary_target.enabled)
        self.assertIsNone(primary_account.app_user_id)
        self.assertTrue(
            primary_account.anki_profile_name.startswith("AnkiBuilderSystem-")
        )
        self.assertTrue(primary_account.account_id.startswith("system-"))
        self.assertEqual(migrated_account.registration_status, "syncing")
        self.assertEqual(migrated_account.sync_status, "pending")
        self.assertEqual(
            migrated_account.anki_profile_name,
            "AnkiBuilderUser-120000000000000101",
        )
        self.assertEqual(len(pending_jobs), 1)
        self.assertEqual(pending_jobs[0]["attempts"], 0)
        self.assertEqual(pending_jobs[0]["profile_count"], 1)
        self.assertIn("app_user_id", queue_columns)
        self.assertIn("work_kind", queue_columns)
        self.assertIn("not_before_at", queue_columns)
        self.assertNotIn("discord_user_id", queue_columns)
        self.assertIn("app_user_id", session_columns)
        self.assertNotIn("user_id", session_columns)

    def test_configured_runtime_cannot_steal_stable_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            )
            endpoint = "http://configured:8765"
            repository.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime_id="configured-a",
                    display_name="Configured A",
                    anki_connect_url=endpoint,
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )

            with self.assertRaisesRegex(
                ValueError,
                "already assigned",
            ):
                repository.runtimes.configure_runtime(
                    AnkiRuntime(
                        runtime_id="configured-b",
                        display_name="Configured B",
                        anki_connect_url=endpoint,
                        enabled=True,
                        created_at="",
                        updated_at="",
                    )
                )
            configured_a = repository.runtimes.runtime_by_id("configured-a")
            configured_b = repository.runtimes.runtime_by_id("configured-b")

        self.assertIsNotNone(configured_a)
        assert configured_a is not None
        self.assertEqual(
            configured_a.anki_connect_url,
            endpoint,
        )
        self.assertIsNone(configured_b)


def _create_production_legacy_database(path: Path) -> None:
    owner_id = "120000000000000101"
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE study_profiles (
                profile_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                anki_connect_url TEXT NOT NULL,
                deck_name TEXT NOT NULL,
                model_name TEXT NOT NULL,
                lookup_deck_name TEXT NOT NULL DEFAULT '',
                source_language TEXT NOT NULL,
                target_language TEXT NOT NULL,
                language_pack_id TEXT NOT NULL,
                card_template_id TEXT NOT NULL,
                owner_user_id TEXT,
                guild_id TEXT,
                channel_id TEXT,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE study_profile_selections (
                user_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE web_app_users (
                user_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL DEFAULT 'admin',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE web_anki_endpoints (
                endpoint_id TEXT PRIMARY KEY,
                owner_user_id TEXT,
                display_name TEXT NOT NULL,
                anki_connect_url TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE web_study_targets (
                target_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL UNIQUE,
                owner_user_id TEXT,
                endpoint_id TEXT NOT NULL,
                display_name TEXT NOT NULL,
                source_language TEXT NOT NULL,
                target_language TEXT NOT NULL,
                language_pack_id TEXT NOT NULL,
                card_template_id TEXT NOT NULL,
                deck_name TEXT NOT NULL,
                lookup_deck_name TEXT NOT NULL DEFAULT '',
                model_name TEXT NOT NULL,
                default_for_language INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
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
            );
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
            );
            CREATE TABLE web_registration_instances (
                id TEXT PRIMARY KEY,
                anki_connect_url TEXT NOT NULL,
                vnc_host TEXT NOT NULL,
                vnc_port INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE web_registration_sessions (
                id TEXT PRIMARY KEY,
                web_session_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                token_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                ended_at TEXT NOT NULL DEFAULT ''
            );
            """
        )
        connection.execute(
            """
            INSERT INTO study_profiles (
                profile_id, display_name, anki_connect_url, deck_name,
                model_name, lookup_deck_name, source_language,
                target_language, language_pack_id, card_template_id,
                owner_user_id, is_default
            ) VALUES (
                'web-324-japanese', 'Japanese', 'http://127.0.0.1:8765',
                'Japanese', 'Japanese JSON Vocab', 'Japanese',
                'en', 'ja', 'japanese', 'japanese-vocab-v1', ?, 1
            )
            """,
            (owner_id,),
        )
        connection.execute(
            """
            INSERT INTO study_profile_selections (user_id, profile_id)
            VALUES (?, 'web-324-japanese')
            """,
            (owner_id,),
        )


        connection.execute(
            """
            INSERT INTO web_app_users (user_id, display_name)
            VALUES (?, 'Existing Japanese User')
            """,
            (owner_id,),
        )
        connection.executemany(
            """
            INSERT INTO web_anki_endpoints (
                endpoint_id, owner_user_id, display_name, anki_connect_url
            ) VALUES (?, ?, ?, 'http://127.0.0.1:8765')
            """,
            (
                ("shared-primary", None, "Primary Anki"),
                ("user-japanese", owner_id, "Japanese Anki"),
            ),
        )
        connection.executemany(
            """
            INSERT INTO web_study_targets (
                target_id, profile_id, owner_user_id, endpoint_id,
                display_name, source_language, target_language,
                language_pack_id, card_template_id, deck_name,
                lookup_deck_name, model_name, default_for_language, enabled
            ) VALUES (?, ?, ?, ?, ?, 'en', ?, ?, ?, ?, ?, ?, 1, 1)
            """,
            (
                (
                    "default-chinese",
                    "default-chinese",
                    None,
                    "shared-primary",
                    "Default Chinese",
                    "zh",
                    "chinese",
                    "chinese-vocab-v1",
                    "Chinese",
                    "Chinese",
                    "Chinese JSON Vocab+++",
                ),
                (
                    "web-324-japanese",
                    "web-324-japanese",
                    owner_id,
                    "user-japanese",
                    "Japanese",
                    "ja",
                    "japanese",
                    "japanese-vocab-v1",
                    "Japanese",
                    "Japanese",
                    "Japanese JSON Vocab",
                ),
            ),
        )
        connection.execute(
            """
            INSERT INTO registered_anki_accounts (
                discord_user_id, display_label, sync_state_json, status,
                created_at, updated_at, last_sync_at, last_sync_status
            ) VALUES (
                ?, 'Existing Japanese User',
                '{"hostNum":2,"syncKey":"existing-key"}', 'active',
                'created', 'updated', 'synced', 'succeeded'
            )
            """,
            (owner_id,),
        )
        connection.execute(
            """
            INSERT INTO anki_user_sync_queue (
                id, discord_user_id, status, attempts, max_attempts,
                error_text, profile_count, created_at, updated_at,
                started_at, finished_at
            ) VALUES (
                'legacy-succeeded', ?, 'succeeded', 1, 3, '', 1,
                'created', 'updated', 'started', 'finished'
            )
            """,
            (owner_id,),
        )
        connection.execute(
            """
            INSERT INTO web_registration_instances (
                id, anki_connect_url, vnc_host, vnc_port, created_at, updated_at
            ) VALUES (
                'registration-1', 'http://registration:8765',
                'registration', 5900, 'created', 'updated'
            )
            """
        )
        connection.execute(
            """
            INSERT INTO web_registration_sessions (
                id, web_session_id, user_id, instance_id, token_hash,
                status, started_at, last_seen_at, ended_at
            ) VALUES (
                'legacy-session', 'browser-1', ?, 'registration-1',
                'hash', 'finished', 'started', 'seen', 'ended'
            )
            """,
            (owner_id,),
        )


if __name__ == "__main__":
    unittest.main()
