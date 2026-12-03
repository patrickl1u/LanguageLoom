"""Registration for the /edit command."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Awaitable

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
    request_context_from_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import (
    send_edit_notes_response,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from anki_builder_app.interfaces.discord.workflows.request_edit_cards import (
    find_edit_notes_and_callback_scope,
)

def register_edit_command(bot: commands.Bot) -> None:
    """Register /edit on the provided Discord bot."""

    container = app_container_for_bot(bot)
    edit_channel_id = container.get(BotConfig).edit_channel_id

    @bot.tree.command(name="edit", description="Edit an existing card in your active study profile.")
    @app_commands.describe(term="Term or phrase to find and edit.")
    async def edit_card(interaction: discord.Interaction, term: str) -> None:
        await _handle_edit_card(
            interaction,
            term,
            container=container,
            edit_channel_id=edit_channel_id,
        )


async def _handle_edit_card(
    interaction: discord.Interaction,
    term: str,
    container: DiscordAppContainer,
    edit_channel_id: int | None,
) -> None:
    if edit_channel_id is not None and interaction.channel_id != edit_channel_id:
        await interaction.response.send_message(
            f"`/edit` only works in <#{edit_channel_id}>.",
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True)
    await _send_edit_response(
        term=term,
        user_id=interaction.user.id,
        send=interaction.followup.send,
        container=container,
        request_context=request_context_from_interaction(interaction),
    )


async def handle_edit_message(message: discord.Message, word: str, container: DiscordAppContainer) -> None:
    """Reply to a plain message with the same editor used by /edit."""
    async with message.channel.typing():
        await _send_edit_response(
            term=word,
            user_id=message.author.id,
            send=message.reply,
            container=container,
            request_context=request_context_from_message(message),
        )


async def _send_edit_response(
    term: str,
    user_id: int,
    send: Callable[..., Awaitable[Any]],
    container: DiscordAppContainer,
    request_context: DiscordRequestContext,
) -> None:
    sessions = container.get(EditSessionService)
    presenter = container.get(DiscordMessagePresenter)
    view_factory = container.get(EditCardViewFactoryService)
    try:
        notes, callback_scope = await asyncio.to_thread(
            find_edit_notes_and_callback_scope,
            container,
            request_context,
            term,
        )
    except Exception as exc:
        await send(f"AnkiConnect error: {exc}")
        return

    if not notes:
        await send(f"No cards found for **{term}**.")
        return

    await send_edit_notes_response(
        send,
        notes=notes,
        selection_term=term,
        user_id=user_id,
        guild_id=request_context.guild_id,
        sessions=sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=view_factory,
    )
