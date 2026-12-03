"""Discord controls for reviewing and saving existing-card definitions."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

from typing import Literal

import discord
import logging
from anki_builder_app.interfaces.anki_write_errors import write_failure_message
from .action_feedback import ActionFeedback
from .anki_write import owned_write_callback

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.content.definition_lookup import (
    DEFAULT_CUSTOM_DEFINITION_SOURCE,
    DefinitionOverride,
    normalize_definition_override,
)
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
)
from anki_builder_app.interfaces.discord.edit_callbacks.definition import (
    EditDefinitionGateway,
)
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
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_definition_presentation import (
    definition_update_preview_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound


class EditDefinitionModal(
    discord.ui.Modal,
    EditSessionBound,
):
    """Collect an explicit definition override for one existing card."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
        delivery: Literal["send", "edit"] = "send",
        default_definition: str = "",
        default_source: str = DEFAULT_CUSTOM_DEFINITION_SOURCE,
    ) -> None:
        super().__init__(title="Custom Definition")
        self._bind_edit_session(session_id, sessions)
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        self.delivery = delivery
        self.definition_input = discord.ui.TextInput(
            label="Definition",
            style=discord.TextStyle.paragraph,
            placeholder="Enter the definition to use on the card...",
            default=default_definition[:1000] or None,
            required=True,
            max_length=1000,
        )
        self.source_input = discord.ui.TextInput(
            label="Definition source (default: custom)",
            placeholder=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            default=default_source[:60] if default_source else None,
            required=False,
            max_length=60,
        )
        self.add_item(self.definition_input)
        self.add_item(self.source_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        override = normalize_definition_override(
            DefinitionOverride(
                definition=str(self.definition_input.value or ""),
                source=str(self.source_input.value or ""),
            )
        )
        if not override.has_definition:
            await interaction.response.send_message(
                "Definition cannot be empty.",
                ephemeral=False,
            )
            return
        display = self.callback_scope.display()
        payload = definition_update_preview_payload(
            self.state,
            self.query.card_template_for_state(self.state),
            override,
            display=display,
        )
        view = DefinitionUpdatePreviewView(
            self.session_id,
            override,
            self.edit_message,
            sessions=self.sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )
        if self.delivery == "edit":
            await edit_discord_payload(
                interaction.response.edit_message,
                payload, display=display,
                view=view,
            )
            return
        await send_discord_payload(
            interaction.response.send_message,
            payload, display=display,
            view=view,
        )


class DefinitionUpdatePreviewView(EditSessionBound, discord.ui.View):
    """Preview controls for an existing-card definition update."""

    def __init__(
        self,
        session_id: EditSessionId,
        override: DefinitionOverride,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._feedback = ActionFeedback()
        self._bind_edit_session(session_id, sessions)
        self.override = normalize_definition_override(override)
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.definitions = EditDefinitionGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return False
        return await self._feedback.available(interaction)

    def _check(self, interaction: discord.Interaction) -> bool:
        return interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    @discord.ui.button(label="Save", style=discord.ButtonStyle.success)
    @owned_write_callback
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Saving definition…", current=lambda: bool(self.sessions.get(self.session_id))) as admitted:
            if not admitted:
                return
            display = self.callback_scope.display()
            try:
                result = await self.callback_scope.container.get(
                    MutationExecutor
                ).run(
                    self.user_id,
                    self.definitions.save,
                    self.state,
                    self.override,
                    mutation_id=interaction.id,
                )
            except EditMutationRecoveryRequiredError as exc:
                for child in self.children:
                    child.disabled = True
                self.stop()
                await interaction.message.edit(view=self)
                await send_mutation_payload(
                    interaction.followup.send,
                    self.presenter.edit_mutation_result(exc.result, str(exc)), display=display,
                    ephemeral=False,
                    container=self.callback_scope.container, context=self.callback_scope.context,
                    mutation=exc.result.mutation,
                )
                return
            except Exception as exc:
                logging.getLogger(__name__).warning("Edit action failed (%s)", type(exc).__name__)
                await interaction.followup.send(write_failure_message(exc), ephemeral=False)
                return
            try:
                await refresh_edit_card_message(
                    self.edit_message.edit,
                    self.session_id,
                    self.sessions,
                    callback_scope=self.callback_scope,
                    presenter=self.presenter,
                    view_factory=self.view_factory,
                )
            except Exception:
                pass
            for child in self.children:
                child.disabled = True
            self.stop()
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.edit_mutation_result(result, "Definition updated."), display=display,
                ephemeral=False,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=result.mutation,
            )

    @discord.ui.button(label="Use Custom Definition", style=discord.ButtonStyle.secondary)
    async def use_custom_definition(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        await interaction.response.send_modal(
            EditDefinitionModal(
                self.session_id,
                self.edit_message,
                sessions=self.sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=self.view_factory,
                delivery="edit",
                default_definition=self.override.definition,
                default_source=DEFAULT_CUSTOM_DEFINITION_SOURCE,
            )
        )

    @discord.ui.button(label="Discard", style=discord.ButtonStyle.danger)
    async def discard(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        for child in self.children:
            child.disabled = True
        self.stop()
        await interaction.response.edit_message(content="Discarded.", embeds=[], view=self)
