"""Discord entry point for admin-approved Anki onboarding."""

from __future__ import annotations

import asyncio

import discord
from discord.ext import commands

from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
)
from anki_builder_app.user_onboarding.service import OnboardingService


def register_setup_command(bot: commands.Bot) -> None:
    """Register the private `/setup` onboarding command."""

    @bot.tree.command(
        name="setup",
        description="Request or continue your private Anki setup.",
    )
    async def setup(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            message = await asyncio.to_thread(
                _setup,
                app_container_for_bot(bot),
                interaction.user.id,
                interaction.user.display_name,
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(
                f"Anki setup failed: {exc}",
                ephemeral=True,
            )


def _setup(
    container: DiscordAppContainer,
    discord_user_id: int,
    display_name: str,
) -> str:
    result = container.get(OnboardingService).request_link(
        discord_user_id=discord_user_id,
        display_name=display_name,
    )
    return f"{result.message}\n{result.url}" if result.url else result.message
