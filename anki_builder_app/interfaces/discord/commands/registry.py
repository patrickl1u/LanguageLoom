"""Registry for plugin-style Discord slash command modules."""

from __future__ import annotations

from discord.ext import commands

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.interfaces.discord.container_access import app_container_for_bot
from anki_builder_app.practice.bootstrap.config import PracticeConfig

from .addcards import register_addcards_command
from .anki_profile import register_anki_profile_command
from .anki_status import register_anki_status_command
from .anki_sync import register_anki_sync_command
from .edit import register_edit_command
from .practice import register_practice_command
from .profile import register_profile_command
from .setup import register_setup_command
from .server import register_server_command
from .translate import register_translate_command


def register_commands(bot: commands.Bot) -> None:
    """Register every slash command module on the provided bot."""
    container = app_container_for_bot(bot)
    practice_config = container.get(PracticeConfig)
    register_anki_status_command(bot)
    register_profile_command(bot)
    register_addcards_command(bot)
    register_translate_command(bot)
    register_anki_sync_command(bot)
    register_setup_command(bot)
    register_server_command(bot)
    register_edit_command(bot)
    if container.get(BotConfig).anki_profile_debug_commands:
        register_anki_profile_command(bot)
    if practice_config.access.enabled:
        register_practice_command(bot)
