"""Registration for debug Anki runtime profile commands."""

from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.workflows.anki_profiles import (
    AnkiRuntimeProfileWorkflow,
)


def register_anki_profile_command(bot: commands.Bot) -> None:
    """Register debug commands for inspecting and loading runtime Anki profiles."""

    group = app_commands.Group(
        name="anki_profile",
        description="Debug your assigned Anki Desktop profile routing.",
    )

    @group.command(name="list", description="Verify your assigned Anki Desktop profile.")
    async def list_profiles(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _list_anki_profiles,
                app_container,
                request_context_from_interaction(interaction),
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Anki profile list failed: {exc}", ephemeral=True)

    @group.command(name="load", description="Verify your assigned Anki Desktop profile.")
    @app_commands.describe(profile_name="Your assigned Anki Desktop profile name.")
    async def load_profile(interaction: discord.Interaction, profile_name: str) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(
                _load_anki_profile,
                app_container,
                profile_name,
                request_context_from_interaction(interaction),
            )
            await interaction.followup.send(message, ephemeral=True)
        except Exception as exc:
            await interaction.followup.send(f"Anki profile load failed: {exc}", ephemeral=True)

    @load_profile.autocomplete("profile_name")
    async def profile_name_autocomplete(
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        try:
            app_container = app_container_for_bot(bot)
            return await asyncio.to_thread(
                _anki_profile_choices,
                app_container,
                current,
                request_context_from_interaction(interaction),
            )
        except Exception:
            return []

    bot.tree.add_command(group)


def _list_anki_profiles(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(AnkiRuntimeProfileWorkflow)
        return workflow.format_profile_list()


def _load_anki_profile(
    container: DiscordAppContainer,
    profile_name: str,
    context: DiscordRequestContext,
) -> str:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(AnkiRuntimeProfileWorkflow)
        return workflow.format_load_result(profile_name)


def _anki_profile_choices(
    container: DiscordAppContainer,
    current: str,
    context: DiscordRequestContext,
) -> list[app_commands.Choice[str]]:
    with container({DiscordRequestContext: context}) as request_container:
        workflow = request_container.get(AnkiRuntimeProfileWorkflow)
        return [
            app_commands.Choice(
                name=suggestion.label,
                value=suggestion.profile_name,
            )
            for suggestion in workflow.autocomplete_profiles(current)
        ]
