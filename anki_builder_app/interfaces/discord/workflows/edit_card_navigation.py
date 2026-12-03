"""Explicit navigation boundary for returning to the Discord card editor."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import discord

from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    state_display_term,
)


class EditCardViewFactory(Protocol):
    """Construct the main editor without coupling child controls to its module."""

    def __call__(
        self,
        session_id: EditSessionId,
        sessions: EditSessionService,
        *,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
    ) -> discord.ui.View:
        """Return a main edit view for one retained session."""
        ...


@dataclass(frozen=True)
class EditCardViewFactoryService:
    """Concrete DI service carrying the main editor constructor."""

    factory: EditCardViewFactory

    def __call__(
        self,
        session_id: EditSessionId,
        sessions: EditSessionService,
        *,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
    ) -> discord.ui.View:
        """Construct the main editor through the injected boundary."""

        return self.factory(
            session_id,
            sessions,
            callback_scope=callback_scope,
            presenter=presenter,
        )


async def refresh_edit_card_message(
    edit_message: Callable[..., Awaitable[Any]],
    session_id: EditSessionId,
    sessions: EditSessionService,
    *,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
) -> None:
    """Refresh one Discord message with current state and a new main edit view."""

    state = sessions.get(session_id).state
    query = EditNoteQueryGateway(
        callback_scope.container,
        callback_scope.context,
    )
    template = query.card_template_for_state(state)
    display = callback_scope.display()
    await edit_discord_payload(
        edit_message,
        presenter.edit_card_preview(
            term=state_display_term(state, template, display=display),
            state=state,
            rendered_card=query.format_edit_card(state),
        ), display=display,
        view=view_factory(
            session_id,
            sessions,
            callback_scope=callback_scope,
            presenter=presenter,
        ),
    )
