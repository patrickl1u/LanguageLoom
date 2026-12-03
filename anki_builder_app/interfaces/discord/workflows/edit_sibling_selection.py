"""Discord selection controls for navigating strict split siblings."""

from __future__ import annotations

import discord

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    note_option_description,
    note_option_label,
    template_field_value,
    truncate_discord_option,
)


class SplitSiblingSelectMenu(discord.ui.Select):
    """Select one existing strict split sibling and open its normal edit view."""

    def __init__(
        self,
        session_ids: tuple[EditSessionId, ...],
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        sibling_sessions = tuple(sessions.get(session_id) for session_id in session_ids)
        self._session_ids_by_note_id = {
            str(session.state.note_id): session.session_id
            for session in sibling_sessions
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
        display = callback_scope.display()
        for session in sibling_sessions[:25]:
            sibling = session.state
            template = query.card_template_for_state(sibling)
            source = template_field_value(
                template,
                sibling.fields,
                template.example_source_field,
            )
            flag = template_field_value(
                template,
                sibling.fields,
                template.example_flag_field,
            )
            description = " / ".join(part for part in (source, flag) if part)
            if not description:
                description = note_option_description(sibling, template, display=display)
            options.append(
                discord.SelectOption(
                    label=note_option_label(sibling, template),
                    value=str(sibling.note_id),
                    description=truncate_discord_option(description, display=display),
                )
            )
        super().__init__(
            placeholder="Which split sibling?",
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
        await refresh_edit_card_message(
            interaction.edit_original_response,
            session_id,
            self._sessions,
            callback_scope=self._callback_scope,
            presenter=self._presenter,
            view_factory=self._view_factory,
        )


class SplitSiblingSelectView(discord.ui.View):
    """View containing split-family sibling navigation."""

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
            SplitSiblingSelectMenu(
                session_ids,
                sessions=sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        )
