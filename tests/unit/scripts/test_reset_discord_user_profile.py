"""Regression coverage for the exact-user onboarding reset command."""

from __future__ import annotations

import tempfile
import sqlite3
import unittest
from pathlib import Path

from anki_builder_app.administration.errors import AdministrationBusyError
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.users.account_repository import SqliteAnkiAccountRepository
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import SqliteUserIdentityRepository
from scripts.reset_discord_user_profile import reset_discord_user_profile


class ResetDiscordUserProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = RuntimeDatabase.initialize(self.root / "profiles.sqlite3")
        with self.database.connect() as connection:
            connection.execute(
                "INSERT INTO web_registration_instances "
                "(id, anki_connect_url, vnc_host, vnc_port, created_at, updated_at) "
                "VALUES ('desktop', 'http://localhost', 'localhost', 5900, '', '')"
            )
            for app_id, discord_id in ((1, "111"), (2, "222")):
                connection.execute(
                    "INSERT INTO app_users (id, display_name) VALUES (?, ?)",
                    (app_id, f"User {app_id}"),
                )
                connection.execute(
                    "INSERT INTO external_identities "
                    "(app_user_id, provider, provider_subject) "
                    "VALUES (?, 'discord', ?)",
                    (app_id, discord_id),
                )
                connection.execute(
                    "INSERT INTO anki_accounts "
                    "(account_id, app_user_id, anki_runtime_id, "
                    "anki_profile_name, registration_status) "
                    "VALUES (?, ?, 'primary', ?, 'registered')",
                    (f"account-{app_id}", app_id, f"Profile-{app_id}"),
                )
                connection.execute(
                    "INSERT INTO user_onboarding_requests (app_user_id, status) "
                    "VALUES (?, 'completed')",
                    (app_id,),
                )
                connection.execute(
                    "INSERT INTO study_targets "
                    "(target_id, app_user_id, anki_account_id, display_name, "
                    "source_language, target_language, language_pack_id, "
                    "card_template_id, deck_name, model_name) "
                    "VALUES (?, ?, ?, 'Chinese', 'en', 'zh', 'chinese', "
                    "'chinese-vocab-v1', 'Deck', 'Model')",
                    (f"target-{app_id}", app_id, f"account-{app_id}"),
                )
                connection.execute(
                    "INSERT INTO anki_user_sync_queue "
                    "(id, app_user_id, status, created_at, updated_at) "
                    "VALUES (?, ?, 'completed', '', '')",
                    (f"job-{app_id}", app_id),
                )
                connection.execute(
                    "INSERT INTO web_registration_sessions "
                    "(id, web_session_id, app_user_id, instance_id, token_hash, "
                    "status, started_at, last_seen_at) "
                    "VALUES (?, ?, ?, 'desktop', 'test-hash', 'finished', '', '')",
                    (f"session-{app_id}", f"web-{app_id}", app_id),
                )
                connection.execute(
                    "INSERT INTO web_registration_publications "
                    "(session_id, app_user_id, sync_job_id, published_at) "
                    "VALUES (?, ?, ?, '')",
                    (f"session-{app_id}", app_id, f"job-{app_id}"),
                )
            connection.commit()
        self.cache = self.root / "profiles" / "target-1" / "cache"
        self.cache.mkdir(parents=True)
        (self.cache / "candidate.json").write_text("cached", encoding="utf-8")
        self.anki_data = self.root / "anki-data" / "collection.anki2"
        self.anki_data.parent.mkdir()
        self.anki_data.write_text("retained", encoding="utf-8")

    def test_preview_does_not_change_any_state(self) -> None:
        result = reset_discord_user_profile(
            runtime_root=self.root, discord_user_id=111
        )
        self.assertEqual(result["action"], "preview")
        self.assertEqual(result["study_target_count"], 1)
        self.assertTrue(self.cache.exists())
        self.assertEqual(self._count("app_users"), 2)

    def test_exact_confirmation_resets_one_user_only(self) -> None:
        with self.assertRaisesRegex(ValueError, "confirmation ID"):
            reset_discord_user_profile(
                runtime_root=self.root, discord_user_id=111, confirm_id=222
            )
        self.assertEqual(self._count("app_users"), 2)

        result = reset_discord_user_profile(
            runtime_root=self.root, discord_user_id=111, confirm_id=111
        )
        self.assertEqual(result["action"], "reset")
        self.assertFalse(self.cache.exists())
        self.assertEqual(self.anki_data.read_text(encoding="utf-8"), "retained")
        with self.database.connect() as connection:
            for table in (
                "app_users", "external_identities", "anki_accounts",
                "user_onboarding_requests", "study_targets",
                "anki_user_sync_queue", "web_registration_sessions",
                "web_registration_publications",
            ):
                self.assertEqual(
                    connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    1,
                    table,
                )
            self.assertEqual(
                connection.execute(
                    "SELECT provider_subject FROM external_identities"
                ).fetchone()[0],
                "222",
            )
            self.assertEqual(
                connection.execute("PRAGMA foreign_key_check").fetchall(), [],
            )
        identities = SqliteUserIdentityRepository(self.database)
        onboarding = OnboardingRepository(
            self.database,
            identities,
            SqliteAnkiAccountRepository(self.database),
            SqliteAnkiUserSyncQueueRepository(self.database),
        )
        fresh = onboarding.request_access(discord_user_id=111, display_name="Fresh")
        self.assertEqual(fresh.status, "requested")
        self.assertNotEqual(fresh.app_user_id, result["app_user_id"])

    def test_active_account_lifecycle_blocks_reset(self) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE anki_accounts SET registration_status = 'syncing' "
                "WHERE app_user_id = 1"
            )
            connection.commit()
        with self.assertRaises(AdministrationBusyError):
            reset_discord_user_profile(
                runtime_root=self.root, discord_user_id=111, confirm_id=111
            )
        self.assertEqual(self._count("app_users"), 2)
        self.assertTrue(self.cache.exists())

    def test_foreign_key_failure_rolls_back_reset_and_preserves_cache(self) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE web_registration_publications SET sync_job_id = 'job-1' "
                "WHERE app_user_id = 2"
            )
            connection.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            reset_discord_user_profile(
                runtime_root=self.root, discord_user_id=111, confirm_id=111
            )
        self.assertTrue(self.cache.exists())
        self.assertEqual(self.anki_data.read_text(encoding="utf-8"), "retained")
        for table in (
            "app_users", "external_identities", "anki_accounts",
            "user_onboarding_requests", "study_targets", "anki_user_sync_queue",
            "web_registration_sessions", "web_registration_publications",
        ):
            self.assertEqual(self._count(table), 2, table)

    def _count(self, table: str) -> int:
        with self.database.connect() as connection:
            return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
