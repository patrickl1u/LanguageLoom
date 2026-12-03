"""Tests for migration of production-shaped legacy study profiles."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class LegacyProfileMigrationTests(unittest.TestCase):
    def test_profiles_and_selection_migrate_without_collapsing_language_targets(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            _create_legacy_profile_database(path)
            first = SqliteMigrationRunner(path, USER_MIGRATIONS[:1]).run()

            users = canonical_user_adapters(path)
            profiles = users.profile_repository()
            app_user = users.identities.user_for_identity("discord", "123")
            migrated = profiles.profiles_for_user_language(123, "japanese")
            selected = profiles.selected_profile_for_user(123)

            profiles.upsert_profile(
                StudyProfile(
                    profile_id="third-japanese",
                    display_name="Third Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Third",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            with sqlite3.connect(path) as connection:
                legacy_count = connection.execute("SELECT COUNT(*) FROM study_profiles").fetchone()[0]
            account = users.accounts.account_for_user(app_user.id)
            account_url = users.runtimes.runtime_by_id(account.anki_runtime_id).anki_connect_url

        self.assertEqual(first.applied_versions, (1,))
        self.assertEqual(
            users.database.migration_result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 2),
        )
        self.assertIsNotNone(app_user)
        self.assertNotEqual(app_user.id, 123)
        self.assertEqual(
            {profile.profile_id for profile in migrated},
            {"web-123-japanese", "custom-japanese"},
        )
        self.assertEqual([profile.profile_id for profile in migrated if profile.is_default], ["custom-japanese"])
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, "custom-japanese")
        self.assertEqual(account_url, "http://anki:8765")
        self.assertEqual(legacy_count, 2)

    def test_projection_only_target_migrates_with_stable_id_and_endpoint(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            _create_legacy_web_projection(path)

            users = canonical_user_adapters(path)
            app_user = users.identities.user_for_identity("discord", "456")
            targets = users.targets.targets_for_user(app_user.id)
            account = users.accounts.account_for_user(app_user.id)
            runtime = users.runtimes.runtime_by_id(account.anki_runtime_id)
            with sqlite3.connect(path) as connection:
                retired_tables = {
                    str(row[0])
                    for row in connection.execute(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table'
                          AND name IN ('web_app_users', 'web_anki_endpoints', 'web_study_targets')
                        """
                    )
                }

        self.assertEqual([target.target_id for target in targets], ["projection-japanese"])
        self.assertTrue(targets[0].default_for_language)
        self.assertEqual(runtime.anki_connect_url, "http://projection-anki:8765")
        self.assertEqual(retired_tables, set())


def _create_legacy_profile_database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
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
            )
            """
        )
        rows = (
            (
                "web-123-japanese",
                "Default Japanese",
                "Japanese::Default",
            ),
            (
                "custom-japanese",
                "Custom Japanese",
                "Japanese::Custom",
            ),
        )
        connection.executemany(
            """
            INSERT INTO study_profiles (
                profile_id, display_name, anki_connect_url, deck_name,
                model_name, source_language, target_language,
                language_pack_id, card_template_id, owner_user_id
            ) VALUES (?, ?, 'http://anki:8765', ?, 'Japanese JSON Vocab',
                      'en', 'ja', 'japanese', 'japanese-vocab-v1', '123')
            """,
            rows,
        )
        connection.execute(
            """
            CREATE TABLE study_profile_selections (
                user_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            "INSERT INTO study_profile_selections (user_id, profile_id) VALUES ('123', 'custom-japanese')"
        )
        connection.execute(
            """
            CREATE TABLE web_app_users (
                user_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL DEFAULT 'admin',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            "INSERT INTO web_app_users (user_id, display_name) VALUES ('123', 'Alice')"
        )


def _create_legacy_web_projection(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE web_app_users (
                user_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                source TEXT NOT NULL DEFAULT 'admin',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            "INSERT INTO web_app_users (user_id, display_name) VALUES ('456', 'Projection User')"
        )
        connection.execute(
            """
            CREATE TABLE web_anki_endpoints (
                endpoint_id TEXT PRIMARY KEY,
                owner_user_id TEXT,
                display_name TEXT NOT NULL,
                anki_connect_url TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            INSERT INTO web_anki_endpoints (
                endpoint_id, owner_user_id, display_name, anki_connect_url
            ) VALUES ('endpoint-456', '456', 'Projection Anki', 'http://projection-anki:8765')
            """
        )
        connection.execute(
            """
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
            )
            """
        )
        connection.execute(
            """
            INSERT INTO web_study_targets (
                target_id, profile_id, owner_user_id, endpoint_id,
                display_name, source_language, target_language,
                language_pack_id, card_template_id, deck_name,
                lookup_deck_name, model_name, default_for_language
            ) VALUES (
                'projection-japanese', 'projection-japanese', '456', 'endpoint-456',
                'Projection Japanese', 'en', 'ja', 'japanese',
                'japanese-vocab-v1', 'Japanese::Projection', 'Japanese',
                'Japanese JSON Vocab', 1
            )
            """
        )


if __name__ == "__main__":
    unittest.main()
