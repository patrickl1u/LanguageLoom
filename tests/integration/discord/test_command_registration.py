"""Tests for Discord slash command registration."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import discord
from discord.ext import commands

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.content.translation import TranslationLanguageRegistry
from tests.helpers.translation import translation_languages
from anki_builder_app.interfaces.discord.commands import register_commands
from anki_builder_app.practice.bootstrap.config import PracticeConfig


EXPECTED_COMMANDS = {
    "addcards",
    "anki_status",
    "anki_sync",
    "edit",
    "profile",
    "setup",
    "server",
    "translate",
}


class CommandRegistrationTests(unittest.TestCase):
    """Verify command modules register the expected slash commands."""

    def test_register_commands_adds_expected_command_names(self) -> None:
        with patch.dict("os.environ", {"ANKI_BUILDER_ENV": "test"}, clear=False):
            bot = _bot_with_container()
            register_commands(bot)

        command_names = {command.name for command in bot.tree.get_commands()}
        self.assertEqual(command_names, EXPECTED_COMMANDS)

        profile = next(command for command in bot.tree.get_commands() if command.name == "profile")
        profile_subcommands = {command.name for command in profile.commands}
        self.assertEqual(
            profile_subcommands,
            {"create", "delete", "diagnose", "settings", "list", "select", "show"},
        )

        server = next(
            command for command in bot.tree.get_commands()
            if command.name == "server"
        )
        self.assertEqual(
            {command.name for command in server.commands},
            {"configure", "status"},
        )

        addcards = next(command for command in bot.tree.get_commands() if command.name == "addcards")
        self.assertEqual(addcards.description, "Add or update cards in your active study profile.")
        self.assertEqual(
            str(addcards._params["terms"].description),
            "One term or phrase per line.",
        )

        edit = next(command for command in bot.tree.get_commands() if command.name == "edit")
        self.assertEqual(edit.description, "Edit an existing card in your active study profile.")
        self.assertEqual(set(edit._params), {"term"})
        self.assertEqual(str(edit._params["term"].description), "Term or phrase to find and edit.")

        translate = next(command for command in bot.tree.get_commands() if command.name == "translate")
        self.assertEqual(translate.description, "Translate English to or from Chinese/Japanese.")
        self.assertEqual(set(translate._params), {"target", "word"})
        target_choices = {choice.value for choice in translate._params["target"].choices}
        self.assertEqual(target_choices, {"zh", "ja", "both"})

    def test_anki_profile_debug_commands_register_when_enabled(self) -> None:
        with patch.dict("os.environ", {"ANKI_BUILDER_ENV": "test"}, clear=False):
            bot = _bot_with_container(_config(anki_profile_debug_commands=True))
            register_commands(bot)

        command_names = {command.name for command in bot.tree.get_commands()}
        self.assertIn("anki_profile", command_names)
        anki_profile = next(command for command in bot.tree.get_commands() if command.name == "anki_profile")
        self.assertEqual({command.name for command in anki_profile.commands}, {"list", "load"})


class _FakeContainer:
    def __init__(
        self,
        practice_config: PracticeConfig,
        bot_config: BotConfig,
    ) -> None:
        self.practice_config = practice_config
        self.bot_config = bot_config

    def get(self, dependency_type: type) -> object:
        if dependency_type is TranslationLanguageRegistry:
            return translation_languages()
        if dependency_type is PracticeConfig:
            return self.practice_config
        if dependency_type is BotConfig:
            return self.bot_config
        raise LookupError(dependency_type)


def _bot_with_container(config: BotConfig | None = None) -> commands.Bot:
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
    bot_config = config or _config()
    bot.service_container = _FakeContainer(  # type: ignore[attr-defined]
        load_app_config(bot_config=bot_config).practice,
        bot_config,
    )
    return bot


def _config(*, anki_profile_debug_commands: bool = False) -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese::Discord Additions",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="runtime/image-map.json",
        auto_add_channels=set(),
        auto_translate_channels=set(),
        deepl_api_key="",
        anki_dry_run=True,
        anki_profile_debug_commands=anki_profile_debug_commands,
    )


if __name__ == "__main__":
    unittest.main()
