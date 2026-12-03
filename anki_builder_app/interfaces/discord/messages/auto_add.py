"""Auto-add Discord messages to Anki from configured channels."""

from __future__ import annotations

from dataclasses import replace
import asyncio
import logging

import discord

from anki_builder_app.interfaces.anki_write_errors import (
    AnkiConnectionNotReadyError,
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.interfaces.discord.workflows.anki_write import admission_feedback
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer, request_context_from_message
from anki_builder_app.interfaces.discord.workflows.selective_add.preparation import (
    send_selective_add_previews,
)
from anki_builder_app.discord_routing import (
    AUTO_ADD_ROUTE,
    DiscordServerRoutingRepository,
)

LOGGER = logging.getLogger(__name__)


class AutoAddCardsMessageHandler:
    """Handle message-based card creation in configured channels."""

    def __init__(
        self,
        routing: DiscordServerRoutingRepository,
        container: DiscordAppContainer,
        max_terms_per_message: int,
        dry_run: bool = False,
    ) -> None:
        self._routing = routing
        self._container = container
        self._max_terms_per_message = max_terms_per_message
        self._dry_run = dry_run

    async def can_handle(self, message: discord.Message) -> bool:
        """Return whether a message should be auto-added to Anki."""
        if self._should_ignore(message):
            return False
        try:
            return await asyncio.to_thread(
                self._can_preview, request_context_from_message(message),
            )
        except Exception as exc:
            LOGGER.warning("Automatic-add eligibility unavailable failure=%s", type(exc).__name__)
            return False

    async def handle(self, message: discord.Message) -> bool:
        """Create independently reviewable add-card sessions from a message."""
        if self._dry_run:
            await message.reply(f"[DRY RUN] Would add to Anki: `{message.content.strip()}`")
            return True

        try:
            request_context = replace(
                request_context_from_message(message),
                admission_progress=admission_feedback(message.reply),
                admission_wait_enabled=True,
            )
            await send_selective_add_previews(
                message.reply,
                container=self._container,
                context=request_context,
                raw_terms=message.content,
                max_terms=self._max_terms_per_message,
            )
        except Exception as exc:
            log_write_failure(
                LOGGER, operation="auto_add_preview", error=exc,
                request_id=str(getattr(message, "id", "") or ""),
            )
            await message.reply(f"Preview unavailable: {write_failure_message(exc)}")
        return True

    def _should_ignore(self, message: discord.Message) -> bool:
        content = (message.content or "").strip()
        return (
            message.author.bot
            or str(message.channel) == "no_bot"
            or not content
            or content.startswith(("http://", "https://", "!", "/", "~"))
        )

    def _can_preview(self, context: DiscordRequestContext) -> bool:
        """Use local metadata only; do not occupy an Anki session for admission."""
        if context.guild_id is None or context.channel_id is None:
            return False
        if not self._routing.routing_for_guild(context.guild_id).allows(
            AUTO_ADD_ROUTE, context.channel_id, user_id=context.user_id,
        ):
            return False
        try:
            with self._container({DiscordRequestContext: context}) as request:
                policy = request.get(AnkiAccessPolicy)
                profile = request.get(StudyProfile)
                policy.ensure_can_write(context=context, profile=profile)
        except (PermissionError, LookupError, ValueError, AnkiConnectionNotReadyError):
            return False
        return True
