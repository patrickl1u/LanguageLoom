"""Registration for the /anki_sync command."""

from __future__ import annotations

import asyncio

import discord
from discord.ext import commands

from anki_builder_app.user_sync.workflow import AnkiUserSyncWorkflow
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)


def register_anki_sync_command(bot: commands.Bot) -> None:
    """Register /anki_sync on the provided Discord bot."""

    @bot.tree.command(name="anki_sync", description="Force Anki to sync with AnkiWeb.")
    async def anki_sync(interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            request_context = request_context_from_interaction(interaction)
            app_container = app_container_for_bot(bot)
            message = await asyncio.to_thread(_sync_anki, app_container, request_context)
            await interaction.followup.send(message, ephemeral=False)
        except Exception as exc:
            await interaction.followup.send(f"Sync failed: {exc}", ephemeral=False)


def _sync_anki(container: DiscordAppContainer, context: DiscordRequestContext) -> str:
    if context.user_id is None:
        raise ValueError("Anki sync requires a Discord user id.")
    identities = container.get(UserIdentityRepository)
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(context.user_id),
    )
    if app_user is None:
        raise LookupError("AnkiWeb registration is required before syncing.")
    workflow = container.get(AnkiUserSyncWorkflow)
    job = workflow.enqueue_for_user(app_user.id)
    account = container.get(AnkiAccountRepository).account_for_user(app_user.id)
    label = account.display_label if account is not None and account.display_label else str(context.user_id)
    return (
        "Anki sync queued.\n"
        f"Account: {label} ({context.user_id})\n"
        f"Deck profiles: {job.profile_count}\n"
        f"Job: {job.id}"
    )
