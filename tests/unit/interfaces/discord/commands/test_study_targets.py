"""Tests for Discord study-target lifecycle commands."""

from __future__ import annotations

from tests.helpers.canonical_users import (
    CanonicalUserAdapters,
    canonical_user_adapters,
)

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from discord import app_commands
from tests.helpers.audit_events import read_persisted_audit_events

from anki_builder_app.composition import (
    DiscordRequestContext,
    create_app_container,
)
from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.interfaces.discord.commands.study_targets import (
    _create_profile,
    _delete_profile,
    _owned_profile_choices,
    register_study_target_commands,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)


class StudyTargetCommandTests(unittest.TestCase):
    def test_create_profile_provisions_persists_and_selects_target(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            _register_account(users, 123)
            with patch.dict(
                "os.environ",
                {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                clear=False,
            ):
                container = create_app_container(
                    load_app_config(bot_config=_config())
                )
                try:
                    message = _create_profile(
                        container,
                        DiscordRequestContext(
                            user_id=123,
                            guild_id=456,
                            channel_id=789,
                        ),
                        "japanese",
                        "Japanese Study",
                        "Japanese::Study",
                        "Japanese",
                        "",
                        "",
                    )
                    repository = container.get(StudyProfileRepository)
                    selected = repository.selected_profile_for_user(123)
                finally:
                    container.close()
            events = read_persisted_audit_events(
                Path(temp_dir) / "profiles.sqlite3",
                event_type="study_target.created",
            )

        self.assertIn("Study target created and selected.", message)
        self.assertIn("ID: `discord-123-japanese-study`", message)
        self.assertIn("Write deck: Japanese::Study", message)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, "discord-123-japanese-study")
        self.assertEqual(events[-1].event_type, "study_target.created")
        self.assertEqual(events[-1].guild_id, 456)

    def test_delete_profile_rejects_bad_confirmation_then_retains_deck(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            _register_account(users, 123)
            with patch.dict(
                "os.environ",
                {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                clear=False,
            ):
                container = create_app_container(
                    load_app_config(bot_config=_config())
                )
                try:
                    _create_profile(
                        container,
                        DiscordRequestContext(user_id=123),
                        "chinese",
                        "Chinese Study",
                        "Chinese::Study",
                        "",
                        "",
                        "user-chinese",
                    )
                    with self.assertRaisesRegex(
                        ValueError,
                        "confirmation must exactly match",
                    ):
                        _delete_profile(
                            container,
                            DiscordRequestContext(user_id=123),
                            "user-chinese",
                            "wrong",
                        )
                    repository = container.get(StudyProfileRepository)
                    self.assertIsNotNone(
                        repository.profile_by_id("user-chinese")
                    )
                    message = _delete_profile(
                        container,
                        DiscordRequestContext(user_id=123),
                        "user-chinese",
                        "user-chinese",
                    )
                    deleted = repository.profile_by_id("user-chinese")
                finally:
                    container.close()

        self.assertIsNone(deleted)
        self.assertIn("Study target deleted.", message)
        self.assertIn("Anki deck retained: Chinese::Study", message)
        self.assertIn("No Anki cards were deleted.", message)

    def test_delete_autocomplete_lists_only_owned_targets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            )
            repository = users.profile_repository()
            _register_account(users, 123)
            _register_account(users, 999)
            repository.upsert_profile(
                StudyProfile(
                    profile_id="mine",
                    display_name="My Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Mine",
                    model_name="Japanese JSON Vocab",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    target_language="ja",
                    owner_user_id=123,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other",
                    display_name="Other Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Other",
                    model_name="Japanese JSON Vocab",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    target_language="ja",
                    owner_user_id=999,
                )
            )
            with patch.dict(
                "os.environ",
                {"ANKI_BUILDER_RUNTIME_DIR": temp_dir},
                clear=False,
            ):
                container = create_app_container(
                    load_app_config(bot_config=_config())
                )
                try:
                    choices = _owned_profile_choices(
                        container,
                        DiscordRequestContext(user_id=123),
                        "japanese",
                    )
                finally:
                    container.close()

        self.assertEqual([choice.value for choice in choices], ["mine"])


class StudyTargetDiscordAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.bot = Mock()
        self.group = app_commands.Group(
            name="profile",
            description="Manage study profiles.",
        )
        register_study_target_commands(self.group, self.bot)

    async def test_create_command_defers_and_sends_success(self) -> None:
        interaction = _interaction()
        command = self.group.get_command("create")
        self.assertIsNotNone(command)
        context = DiscordRequestContext(user_id=123)
        container = Mock()

        with (
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "request_context_from_interaction",
                return_value=context,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "app_container_for_bot",
                return_value=container,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "asyncio.to_thread",
                new=AsyncMock(return_value="created"),
            ) as to_thread,
        ):
            await command.callback(
                interaction,
                app_commands.Choice(name="Chinese", value="chinese"),
                "Chinese Study",
                "Chinese",
                "",
                "",
                "my-chinese",
            )

        interaction.response.defer.assert_awaited_once_with(
            thinking=True,
            ephemeral=True,
        )
        to_thread.assert_awaited_once()
        self.assertEqual(
            to_thread.await_args.args[1:],
            (
                container,
                context,
                "chinese",
                "Chinese Study",
                "Chinese",
                "",
                "",
                "my-chinese",
            ),
        )
        interaction.followup.send.assert_awaited_once_with(
            "created",
            ephemeral=True,
        )

    async def test_create_command_reports_failure(self) -> None:
        interaction = _interaction()
        command = self.group.get_command("create")
        self.assertIsNotNone(command)

        with patch(
            "anki_builder_app.interfaces.discord.commands.study_targets."
            "request_context_from_interaction",
            side_effect=ValueError("not registered"),
        ):
            await command.callback(
                interaction,
                app_commands.Choice(name="Japanese", value="japanese"),
                "Japanese Study",
            )

        interaction.followup.send.assert_awaited_once_with(
            "Profile creation failed: not registered",
            ephemeral=True,
        )

    async def test_delete_command_sends_success_and_reports_failure(self) -> None:
        command = self.group.get_command("delete")
        self.assertIsNotNone(command)
        context = DiscordRequestContext(user_id=123)
        container = Mock()
        success = _interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "request_context_from_interaction",
                return_value=context,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "app_container_for_bot",
                return_value=container,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "asyncio.to_thread",
                new=AsyncMock(return_value="deleted"),
            ) as to_thread,
        ):
            await command.callback(success, "my-chinese", "my-chinese")

        to_thread.assert_awaited_once()
        self.assertEqual(
            to_thread.await_args.args[1:],
            (container, context, "my-chinese", "my-chinese"),
        )
        success.followup.send.assert_awaited_once_with(
            "deleted",
            ephemeral=True,
        )

        failure = _interaction()
        with patch(
            "anki_builder_app.interfaces.discord.commands.study_targets."
            "request_context_from_interaction",
            side_effect=ValueError("not registered"),
        ):
            await command.callback(failure, "my-chinese", "my-chinese")

        failure.followup.send.assert_awaited_once_with(
            "Profile deletion failed: not registered",
            ephemeral=True,
        )

    async def test_delete_autocomplete_returns_choices_and_handles_failure(
        self,
    ) -> None:
        command = self.group.get_command("delete")
        self.assertIsNotNone(command)
        autocomplete = command._params["target_id"].autocomplete
        self.assertTrue(callable(autocomplete))
        interaction = _interaction()
        expected = [app_commands.Choice(name="Chinese", value="my-chinese")]
        context = DiscordRequestContext(user_id=123)
        container = Mock()

        with (
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "request_context_from_interaction",
                return_value=context,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "app_container_for_bot",
                return_value=container,
            ),
            patch(
                "anki_builder_app.interfaces.discord.commands.study_targets."
                "asyncio.to_thread",
                new=AsyncMock(return_value=expected),
            ) as to_thread,
        ):
            result = await autocomplete(interaction, "chi")
        self.assertEqual(result, expected)
        to_thread.assert_awaited_once()
        self.assertEqual(
            to_thread.await_args.args[1:],
            (container, context, "chi"),
        )

        with patch(
            "anki_builder_app.interfaces.discord.commands.study_targets."
            "request_context_from_interaction",
            side_effect=ValueError("missing user"),
        ):
            result = await autocomplete(interaction, "chi")
        self.assertEqual(result, [])

    def test_helpers_require_a_discord_user(self) -> None:
        container = Mock()
        context = DiscordRequestContext()
        with self.assertRaisesRegex(ValueError, "creation requires"):
            _create_profile(
                container,
                context,
                "chinese",
                "Chinese",
                "",
                "",
                "",
                "",
            )
        with self.assertRaisesRegex(ValueError, "deletion requires"):
            _delete_profile(container, context, "target", "target")
        self.assertEqual(_owned_profile_choices(container, context, ""), [])

    def test_autocomplete_filters_and_limits_owned_targets(self) -> None:
        profiles = tuple(
            StudyProfile(
                profile_id=f"target-{index:02d}",
                display_name=f"Target {index:02d}",
                anki_runtime_id="primary",
                deck_name=f"Chinese::{index:02d}",
                model_name="Chinese JSON Vocab+++",
                owner_user_id=123,
            )
            for index in range(26)
        )
        lifecycle = Mock()
        lifecycle.owned_targets.return_value = profiles
        container = Mock()
        container.get.return_value = lifecycle
        context = DiscordRequestContext(user_id=123)

        self.assertEqual(
            _owned_profile_choices(container, context, "not-present"),
            [],
        )
        choices = _owned_profile_choices(container, context, "")

        self.assertEqual(len(choices), 25)
        self.assertEqual(choices[0].value, "target-00")
        self.assertEqual(choices[-1].value, "target-24")


def _interaction() -> SimpleNamespace:
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


def _config() -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key="",
        anki_dry_run=True,
    )


def _register_account(
    users: CanonicalUserAdapters,
    discord_user_id: int,
) -> None:
    app_user = users.identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        f"Discord User {int(discord_user_id)}",
    )
    users.accounts.upsert_account(
        AnkiAccount(
            account_id=f"user-{app_user.id}",
            app_user_id=app_user.id,
            display_label=f"Discord User {int(discord_user_id)}",
            anki_runtime_id="primary",
            anki_profile_name=f"AnkiBuilderUser-{int(discord_user_id)}",
            registration_status="registered",
            sync_status="succeeded",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json='{"syncKey":"test-key"}',
            created_at="",
            updated_at="",
        )
    )


if __name__ == "__main__":
    unittest.main()
