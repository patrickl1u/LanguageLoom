"""Tests for Discord /anki_sync command helpers."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import importlib.util
from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.interfaces.discord.commands.anki_sync import _sync_anki
from anki_builder_app.study_profiles.models import StudyProfile


class AnkiSyncCommandTests(unittest.TestCase):
    """Verify /anki_sync queues user-level AnkiWeb sync jobs through DI."""

    def test_sync_queues_registered_user_without_profile_fallback(self) -> None:
        if importlib.util.find_spec("discord") is None:
            self.skipTest("discord package is not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                profile_path = Path(temp_dir) / "profiles.sqlite3"
                users = canonical_user_adapters(profile_path)
                repository = users.profile_repository()
                repository.upsert_profile(
                    StudyProfile(
                        profile_id="profile-b",
                        display_name="Profile B",
                        anki_runtime_id="primary",
                        deck_name="Chinese::Profile B",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=1,
                    )
                )
                app_user = users.identities.user_for_identity("discord", "1")
                account = users.accounts.account_for_user(app_user.id)
                users.accounts.upsert_account(
                    replace(
                        account,
                        display_label="Profile B Account",
                        registration_status="registered",
                        registration_payload_json='{"syncKey":"secret"}',
                    )
                )
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    message = _sync_anki(
                        container,
                        DiscordRequestContext(user_id=1),
                    )
                finally:
                    container.close()
                jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertIn("Anki sync queued.", message)
        self.assertIn("Account: Profile B Account (1)", message)
        self.assertIn("Deck profiles: 1", message)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].app_user_id, app_user.id)

    def test_sync_requires_registered_account(self) -> None:
        if importlib.util.find_spec("discord") is None:
            self.skipTest("discord package is not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                canonical_user_adapters(
                    Path(temp_dir) / "profiles.sqlite3"
                )
                container = create_app_container(load_app_config(bot_config=_config()))
                try:
                    with self.assertRaisesRegex(LookupError, "registration is required"):
                        _sync_anki(container, DiscordRequestContext(user_id=1))
                finally:
                    container.close()
                users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
                jobs = SqliteAnkiUserSyncQueueRepository(users.database).list_jobs()

        self.assertEqual(jobs, [])


def _config(deck_name: str = "Chinese::Discord Additions") -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name=deck_name,
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key="",
        anki_dry_run=True,
    )


if __name__ == "__main__":
    unittest.main()
