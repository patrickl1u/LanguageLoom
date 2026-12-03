"""Tests for Discord command registration policy."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.interfaces.discord.commands.registry import register_commands
from anki_builder_app.practice.bootstrap.config import PracticeConfig


class CommandRegistryTests(unittest.TestCase):
    def test_registers_core_commands_and_skips_optional_features(self) -> None:
        bot = _bot(_practice_config(enabled=False))

        with _patched_registrars() as calls:
            register_commands(bot)

        self.assertEqual(calls["status"].call_count, 1)
        self.assertEqual(calls["profile"].call_count, 1)
        self.assertEqual(calls["addcards"].call_count, 1)
        self.assertEqual(calls["translate"].call_count, 1)
        self.assertEqual(calls["sync"].call_count, 1)
        self.assertEqual(calls["edit"].call_count, 1)
        self.assertEqual(calls["setup"].call_count, 1)
        self.assertEqual(calls["server"].call_count, 1)
        self.assertFalse(calls["anki_profile"].called)
        self.assertFalse(calls["practice"].called)

    def test_registers_anki_profile_debug_command_when_enabled(self) -> None:
        bot = _bot(
            _practice_config(enabled=False),
            _bot_config(anki_profile_debug_commands=True),
        )

        with _patched_registrars() as calls:
            register_commands(bot)

        self.assertEqual(calls["anki_profile"].call_count, 1)

    def test_registers_practice_when_exercises_enabled(self) -> None:
        bot = _bot(_practice_config(enabled=True))

        with _patched_registrars() as calls:
            register_commands(bot)

        self.assertEqual(calls["practice"].call_count, 1)


def _bot(
    practice_config: PracticeConfig,
    bot_config: BotConfig | None = None,
):
    return SimpleNamespace(
        service_container=_Container(
            practice_config,
            bot_config or _bot_config(),
        )
    )


def _practice_config(*, enabled: bool):
    return SimpleNamespace(access=SimpleNamespace(enabled=enabled))


class _Container:
    def __init__(self, practice_config, bot_config) -> None:
        self.practice_config = practice_config
        self.bot_config = bot_config

    def get(self, requested_type):
        self.requested_type = requested_type
        if requested_type is PracticeConfig:
            return self.practice_config
        if requested_type is BotConfig:
            return self.bot_config
        raise LookupError(requested_type)


def _bot_config(*, anki_profile_debug_commands: bool = False) -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese",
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


class _patched_registrars:
    def __enter__(self):
        patches = {
            "status": patch("anki_builder_app.interfaces.discord.commands.registry.register_anki_status_command"),
            "profile": patch("anki_builder_app.interfaces.discord.commands.registry.register_profile_command"),
            "addcards": patch("anki_builder_app.interfaces.discord.commands.registry.register_addcards_command"),
            "translate": patch("anki_builder_app.interfaces.discord.commands.registry.register_translate_command"),
            "sync": patch("anki_builder_app.interfaces.discord.commands.registry.register_anki_sync_command"),
            "edit": patch("anki_builder_app.interfaces.discord.commands.registry.register_edit_command"),
            "setup": patch("anki_builder_app.interfaces.discord.commands.registry.register_setup_command"),
            "server": patch("anki_builder_app.interfaces.discord.commands.registry.register_server_command"),
            "anki_profile": patch("anki_builder_app.interfaces.discord.commands.registry.register_anki_profile_command"),
            "practice": patch("anki_builder_app.interfaces.discord.commands.registry.register_practice_command"),
        }
        self._active = {name: patcher.start() for name, patcher in patches.items()}
        self._patches = patches
        return self._active

    def __exit__(self, exc_type, exc, tb):
        del exc_type, exc, tb
        for patcher in self._patches.values():
            patcher.stop()


if __name__ == "__main__":
    unittest.main()
