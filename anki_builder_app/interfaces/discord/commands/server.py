"""Discord server routing configuration commands."""

from __future__ import annotations

import asyncio

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.discord_routing import (
    AUTO_ADD_ROUTE,
    AUTO_TRANSLATE_ROUTE,
    DiscordServerRouting,
    DiscordServerRoutingService,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
)


ROUTE_CHOICES = [
    app_commands.Choice(name="Automatic card previews", value=AUTO_ADD_ROUTE),
    app_commands.Choice(
        name="Automatic translation", value=AUTO_TRANSLATE_ROUTE,
    ),
]


def register_server_command(bot: commands.Bot) -> None:
    """Register guild-only automatic-channel administration."""

    group = app_commands.Group(
        name="server",
        description="Configure this server's Anki Builder channels.",
        guild_only=True,
    )

    @group.command(
        name="configure",
        description="Enable or disable an automatic channel in this server.",
    )
    @app_commands.describe(
        feature="Automatic behavior to configure.",
        channel="Channel to enable or disable.",
        enabled="Enable this route; turn off to remove it.",
    )
    @app_commands.choices(feature=ROUTE_CHOICES)
    @app_commands.default_permissions(manage_guild=True)
    async def configure(
        interaction: discord.Interaction,
        feature: app_commands.Choice[str],
        channel: discord.TextChannel,
        enabled: bool = True,
    ) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            if channel.guild.id != _guild_id(interaction):
                raise PermissionError("Choose a channel in this server.")
            message = await asyncio.to_thread(
                _configure,
                app_container_for_bot(bot),
                guild_id=_guild_id(interaction),
                route_kind=feature.value,
                channel_id=channel.id,
                enabled=enabled,
                actor_discord_user_id=interaction.user.id,
                actor_can_manage_guild=bool(
                    getattr(interaction.permissions, "manage_guild", False)
                ),
            )
        except PermissionError as exc:
            message = str(exc)
        except Exception:
            message = "Server routing could not be updated. Try again shortly."
        await interaction.followup.send(message, ephemeral=True)

    @group.command(
        name="status",
        description="Show automatic channels configured for this server.",
    )
    async def server_status(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            message = await asyncio.to_thread(
                _status,
                app_container_for_bot(bot),
                guild_id=_guild_id(interaction),
            )
        except Exception:
            message = "Server routing status is temporarily unavailable."
        await interaction.followup.send(message, ephemeral=True)

    bot.tree.add_command(group)


def _configure(
    container: DiscordAppContainer,
    *,
    guild_id: int,
    route_kind: str,
    channel_id: int,
    enabled: bool,
    actor_discord_user_id: int,
    actor_can_manage_guild: bool,
) -> str:
    routing = container.get(DiscordServerRoutingService).configure(
        guild_id=guild_id,
        route_kind=route_kind,
        channel_id=channel_id,
        enabled=enabled,
        actor_discord_user_id=actor_discord_user_id,
        actor_can_manage_guild=actor_can_manage_guild,
    )
    action = "enabled" if enabled else "disabled"
    return (
        f"{_route_label(route_kind)} {action} for <#{channel_id}>.\n"
        f"{_format_status(routing)}"
    )


def _status(container: DiscordAppContainer, *, guild_id: int) -> str:
    routing = container.get(DiscordServerRoutingService).status(
        guild_id=guild_id,
    )
    return _format_status(routing)


def _format_status(routing: DiscordServerRouting) -> str:
    return "\n".join((
        "Automatic message routing:",
        "- Card previews: " + _format_channels(routing.auto_add_channel_ids),
        "- Migrated owner-only previews: " + _format_channels(frozenset(
            channel_id for channel_id, _owner in routing.owner_auto_add_channels
            if channel_id not in routing.auto_add_channel_ids
        )),
        "Automatic previews require a completed personal Anki connection and confirmation to save.",
        "- Translation: " + _format_channels(
            routing.auto_translate_channel_ids
        ),
    ))


def _format_channels(channel_ids: frozenset[int]) -> str:
    if not channel_ids:
        return "disabled"
    return ", ".join(f"<#{channel_id}>" for channel_id in sorted(channel_ids))


def _route_label(route_kind: str) -> str:
    if route_kind == AUTO_ADD_ROUTE:
        return "Automatic card previews"
    if route_kind == AUTO_TRANSLATE_ROUTE:
        return "Automatic translation"
    raise ValueError("unsupported Discord route kind")


def _guild_id(interaction: discord.Interaction) -> int:
    if interaction.guild_id is None:
        raise PermissionError("This command is available only inside a server.")
    return int(interaction.guild_id)
