"""Tests for Discord /anki_status command helpers."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

from dataclasses import replace
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.interfaces.discord.commands.anki_status import (
    _check_anki_status, register_anki_status_command,
)
from anki_builder_app.user_sync.status import UserSyncStatus, UserSyncStatusService
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER


class AnkiStatusCommandTests(unittest.TestCase):
    """Verify /anki_status reads saved sync state without contacting Anki."""

    def test_status_reads_account_without_runtime_session(self) -> None:
        if importlib.util.find_spec("discord") is None:
            self.skipTest("discord package is not installed")

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.dict("os.environ", {"ANKI_BUILDER_RUNTIME_DIR": temp_dir}, clear=False):
                users = canonical_user_adapters(
                    Path(temp_dir) / "profiles.sqlite3"
                )
                profiles = users.profile_repository()
                profiles.upsert_profile(
                    StudyProfile(
                        profile_id="default-chinese",
                        display_name="Default Chinese",
                        anki_runtime_id="primary",
                        deck_name="Chinese::Dry Run",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=1,
                    )
                )
                profiles.select_profile_for_user(1, "default-chinese")
                user = users.identities.user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    "1",
                )
                if user is None:
                    raise AssertionError("test profile owner was not persisted")
                account = users.accounts.account_for_user(user.id)
                if account is None:
                    raise AssertionError("test profile account was not persisted")
                users.accounts.upsert_account(
                    replace(
                        account,
                        registration_status="registered",
                        registration_payload_json='{"syncKey":"test-key"}',
                    )
                )
                container = create_app_container(
                    load_app_config(bot_config=_config(deck_name="Chinese::Dry Run"))
                )
                try:
                    message = _check_anki_status(
                        container,
                        DiscordRequestContext(user_id=1, guild_id=2, channel_id=3),
                    )
                finally:
                    container.close()

        self.assertIn("Your Anki account is connected", message)
        self.assertNotIn("AnkiConnect: ok", message)



class AnkiStatusPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_keeps_success_and_failure_private(self):
        class Tree:
            def command(self, **_kwargs):
                def register(callback):
                    self.callback = callback
                    return callback
                return register

        class Reader:
            def read(self, *, provider, subject, mutation_id):
                if subject == "2":
                    raise RuntimeError("database unavailable")
                return UserSyncStatus("media_pending")

        service = UserSyncStatusService(Reader())

        class Container:
            def get(self, dependency):
                if dependency is not UserSyncStatusService:
                    raise AssertionError("status must not acquire a runtime service")
                return service

        tree = Tree()
        register_anki_status_command(SimpleNamespace(tree=tree, service_container=Container()))
        for user_id in (1, 2):
            interaction = SimpleNamespace(
                user=SimpleNamespace(id=user_id),
                response=SimpleNamespace(defer=AsyncMock()),
                followup=SimpleNamespace(send=AsyncMock()),
            )
            await tree.callback(interaction)
            interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
            self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
            self.assertIn("Audio is still uploading" if user_id == 1 else "Status check failed", interaction.followup.send.await_args.args[0])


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
