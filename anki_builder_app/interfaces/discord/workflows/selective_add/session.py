"""Selective-add Discord session ownership and creation."""

from __future__ import annotations

from collections.abc import Callable
import logging

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    interaction_matches_owner_scope,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)


LOGGER = logging.getLogger(__name__)


class SelectiveSessionBound:
    """Resolve selective-add progress through the shared session store."""

    def _bind_selective_session(
        self,
        session_id: EditSessionId,
        sessions: SelectiveAddSessionService,
    ) -> None:
        self._session_id = session_id
        self._sessions = sessions

    @property
    def session_id(self) -> EditSessionId:
        return self._session_id

    @property
    def sessions(self) -> SelectiveAddSessionService:
        return self._sessions

    @property
    def selection(self) -> SelectiveSenseSelection:
        return self._sessions.get(self._session_id).selection

    @property
    def preview(self) -> SelectiveAddPreview:
        return self.selection.preview

    @property
    def user_id(self) -> int:
        return self._sessions.get(self._session_id).user_id

    def update_selection(
        self,
        transition: Callable[
            [SelectiveSenseSelection],
            SelectiveSenseSelection,
        ],
    ) -> SelectiveSenseSelection:
        return self._sessions.update(self._session_id, transition)

    def navigate_selection(
        self,
        transition: Callable[
            [SelectiveSenseSelection],
            SelectiveSenseSelection,
        ],
    ) -> SelectiveSenseSelection:
        """Change only presentation position while retaining provenance."""

        return self._sessions.navigate(self._session_id, transition)


class SelectiveAddLoadingView(discord.ui.View):
    """Empty replacement view while a selective-add step is running."""

    def __init__(self) -> None:
        super().__init__(timeout=60)


async def check_session_owner(
    interaction: discord.Interaction,
    owner_id: int,
    guild_id: int | None,
) -> bool:
    """Reject callbacks outside the session's exact owner and server scope."""

    user_id = getattr(getattr(interaction, "user", None), "id", None)
    if user_id != owner_id:
        await interaction.response.send_message(
            "Not your session.",
            ephemeral=True,
        )
        return False
    if not interaction_matches_owner_scope(
        interaction, user_id=owner_id, guild_id=guild_id,
    ):
        await interaction.response.send_message(
            "This session belongs to a different server context.",
            ephemeral=True,
        )
        return False
    return True


async def check_live_session_owner(
    interaction: discord.Interaction,
    session_id: EditSessionId,
    sessions: SelectiveAddSessionService,
) -> bool:
    """Require a live selective-add session owned by the submitter."""

    try:
        current = sessions.get(session_id)
    except EditSessionNotFound:
        await interaction.response.send_message(
            "This add-card session is no longer active.",
            ephemeral=True,
        )
        return False
    return await check_session_owner(
        interaction,
        current.user_id,
        current.guild_id,
    )


async def deliver_terminal_status(
    interaction: discord.Interaction,
    content: str,
    *,
    operation: str,
) -> None:
    """Clear the source interaction, falling back to a logged follow-up."""

    try:
        await interaction.message.edit(
            content=content,
            embeds=[],
            view=None,
        )
        return
    except Exception:
        LOGGER.exception(
            "Could not edit selective-add terminal status for %s; "
            "sending a follow-up",
            operation,
        )
    try:
        await interaction.followup.send(content)
    except Exception:
        LOGGER.exception(
            "Could not send selective-add terminal follow-up for %s",
            operation,
        )


def create_selective_add_session(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    preview: SelectiveAddPreview,
) -> tuple[EditSessionId, SelectiveAddSessionService]:
    """Persist one preview and return its opaque owner-scoped session id."""

    if context.user_id is None:
        raise ValueError(
            "Cannot start a selective add session without a Discord user id."
        )
    sessions = container.get(SelectiveAddSessionService)
    profile_id = preview.profile_id.strip()
    if not profile_id:
        raise ValueError(
            "Cannot start a selective add session without a resolved study profile."
        )
    session_id = sessions.create(
        SelectiveSenseSelection(preview),
        user_id=context.user_id,
        guild_id=context.guild_id,
    )
    return session_id, sessions
