"""Registration for the /anki_status command."""

from __future__ import annotations

import asyncio

import discord
from discord.ext import commands

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.user_sync.status import UserSyncStatusService
from anki_builder_app.interfaces.sync_status import sync_status_text
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)


def register_anki_status_command(bot: commands.Bot) -> None:
    """Register /anki_status on the provided Discord bot."""

    @bot.tree.command(name="anki_status", description="Check your saved card and audio sync status.")
    async def anki_status(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(_check_anki_status, app_container, request_context)
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Status check failed: {exc}", ephemeral=True)


def _check_anki_status(container: DiscordAppContainer, context: DiscordRequestContext) -> str:
    if context.user_id is None:
        return "Use /anki_status from your own Discord account."
    status = container.get(UserSyncStatusService).for_discord_user(context.user_id)
    return sync_status_text(status) if status is not None else "Sync status is unavailable."
