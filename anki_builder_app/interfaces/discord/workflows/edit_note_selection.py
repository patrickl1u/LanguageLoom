"""Discord presentation for choosing one note from duplicate edit matches."""

from __future__ import annotations

import discord

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.workflows.note_state import NoteEditState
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
    DiscordSend,
    edit_discord_payload,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    note_option_description,
    note_option_label,
    state_display_term,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
)


async def send_edit_notes_response(
    send: DiscordSend,
    *,
    notes: list[NoteEditState],
    selection_term: str,
    user_id: int,
    guild_id: int | None,
    sessions: EditSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
) -> None:
    """Open one exact note or present an exact-note selector."""

    if not notes:
        raise ValueError("Cannot open the card editor without an editable note.")
    display = callback_scope.display()
    if len(notes) == 1:
        state = notes[0]
        session_id = sessions.create(
            state,
            user_id=user_id,
            guild_id=guild_id,
        )
        query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        template = query.card_template_for_state(state)
        await send_discord_payload(
            send,
            presenter.edit_card_preview(
                term=state_display_term(state, template, display=display),
                state=state,
                rendered_card=query.format_edit_card(state),
            ), display=display,
            view=view_factory(
                session_id,
                sessions=sessions,
                callback_scope=callback_scope,
                presenter=presenter,
            ),
        )
        return

    session_ids = sessions.create_many(
        notes,
        user_id=user_id,
        guild_id=guild_id,
    )
    await send_discord_payload(
        send,
        presenter.note_selection(
            term=selection_term,
            notes=notes,
            action="edit",
        ), display=display,
        view=NoteSelectView(
            session_ids,
            sessions=sessions,
            callback_scope=callback_scope,
            presenter=presenter,
            view_factory=view_factory,
        ),
    )


class NoteSelectMenu(discord.ui.Select):
    """Choose one repository-backed edit session by note id."""

    def __init__(
        self,
        session_ids: tuple[EditSessionId, ...],
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        selected_sessions = tuple(sessions.get(session_id) for session_id in session_ids)
        self._session_ids_by_note_id = {
            str(session.state.note_id): session.session_id
            for session in selected_sessions
        }
        self._sessions = sessions
        self._callback_scope = callback_scope
        query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self._presenter = presenter
        self._view_factory = view_factory
        options = []
        for session in selected_sessions:
            state = session.state
            template = query.card_template_for_state(state)
            options.append(
                discord.SelectOption(
                    label=note_option_label(state, template),
                    value=str(state.note_id),
                    description=note_option_description(state, template, display=callback_scope.display()),
                )
            )
        super().__init__(
            placeholder="Which card to edit?",
            options=options,
            min_values=1,
            max_values=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        session_id = self._session_ids_by_note_id[self.values[0]]
        session = self._sessions.get(session_id)
        if not interaction_matches_owner_scope(
            interaction,
            user_id=session.user_id,
            guild_id=session.guild_id,
        ):
            await interaction.response.send_message("Not your session.", ephemeral=False)
            return
        await interaction.response.defer()
        state = session.state
        query = EditNoteQueryGateway(
            self._callback_scope.container,
            self._callback_scope.context,
        )
        template = query.card_template_for_state(state)
        display = self._callback_scope.display()
        await edit_discord_payload(
            interaction.edit_original_response,
            self._presenter.edit_card_preview(
                term=state_display_term(state, template, display=display),
                state=state,
                rendered_card=query.format_edit_card(state),
            ), display=display,
            view=self._view_factory(
                session_id,
                sessions=self._sessions,
                callback_scope=self._callback_scope,
                presenter=self._presenter,
            ),
        )


class NoteSelectView(discord.ui.View):
    """Short-lived duplicate-note selection container."""

    def __init__(
        self,
        session_ids: tuple[EditSessionId, ...],
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=120)
        self.add_item(
            NoteSelectMenu(
                session_ids,
                sessions=sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        )
