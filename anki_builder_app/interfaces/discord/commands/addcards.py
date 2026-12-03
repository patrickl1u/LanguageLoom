"""Registration for the /addcards command."""

from __future__ import annotations

from dataclasses import replace
import logging

import discord
from discord import app_commands
from discord.ext import commands

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_interaction_write,
)
from anki_builder_app.deck_content.models import UpsertSummary
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    app_container_for_bot,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    DiscordSend,
)
from anki_builder_app.interfaces.discord.workflows.request_add_cards import (
    upsert_cards_for_request,
)
from anki_builder_app.interfaces.discord.workflows.add_card_undo import (
    send_add_cards_summary_with_actions,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preparation import (
    send_selective_add_preview,
)

LOGGER = logging.getLogger(__name__)


def register_addcards_command(bot: commands.Bot) -> None:
    """Register /addcards on the provided Discord bot."""

    @bot.tree.command(name="addcards", description="Add or update cards in your active study profile.")
    @app_commands.describe(
        terms="One term or phrase per line."
    )
    @owned_interaction_write
    async def addcards(interaction: discord.Interaction, terms: str) -> None:
        await interaction.response.defer(thinking=True)
        committed = False
        try:
            request_context = replace(
                request_context_from_interaction(interaction),
                admission_progress=admission_feedback(interaction.followup.send),
                admission_wait_enabled=True,
            )
            app_container = app_container_for_bot(bot)
            if await _try_send_selective_add_preview(
                interaction.followup.send,
                app_container,
                request_context,
                terms,
            ):
                return
            summary = await app_container.get(MutationExecutor).run(
                request_context.user_id,
                _add_cards,
                app_container,
                request_context,
                terms,
            )
            committed = True
            presenter = app_container.get(DiscordMessagePresenter)
            await send_add_cards_summary_with_actions(
                interaction.followup.send,
                presenter=presenter,
                summary=summary,
                container=app_container,
                context=request_context,
            )
        except Exception as exc:
            log_write_failure(
                LOGGER, operation="addcards_command", error=exc,
                request_id=str(getattr(interaction, "id", "") or ""),
            )
            await interaction.followup.send(
                "Cards were saved, but the result could not be displayed. Do not retry."
                if committed
                else f"Add failed: {write_failure_message(exc)}"
            )


def _add_cards(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    terms: str,
) -> UpsertSummary:
    return upsert_cards_for_request(container, context, terms)


async def _try_send_selective_add_preview(
    send: DiscordSend,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    terms: str,
) -> bool:
    return await send_selective_add_preview(
        send,
        container=container,
        context=context,
        raw_terms=terms,
    )
