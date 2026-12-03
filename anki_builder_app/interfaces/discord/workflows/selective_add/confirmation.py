"""Dictionary-match confirmation stage for selective add."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

from anki_builder_app.concurrency.lookup import LookupExecutor

import discord
from ..action_feedback import ActionFeedback
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
)
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
)
from anki_builder_app.interfaces.discord.presentation import (
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_preview_payload,
)
from .requests import (
    confirm_dictionary_match_for_request,
    context_for_interaction,
)
from .session import (
    check_session_owner,
)

from .preview import SelectiveAddPreviewView
from .session import create_selective_add_session


class DictionaryMatchConfirmationView(discord.ui.View):
    """Owner-scoped choice between a suggested form and exact input."""

    def __init__(
        self,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        confirmation: DictionaryMatchConfirmation,
    ) -> None:
        super().__init__(timeout=600)
        if context.user_id is None:
            raise ValueError(
                "Cannot confirm a dictionary match without a Discord user id."
            )
        self.container = container
        self.context = context
        self.confirmation = confirmation
        self.owner_id = context.user_id
        self._feedback = ActionFeedback()
        self._completed = False

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        return await check_session_owner(
            interaction, self.owner_id, self.context.guild_id,
        )

    async def _show_preview(
        self,
        interaction: discord.Interaction,
        *,
        use_suggested: bool,
    ) -> None:
        if not await self.interaction_check(interaction):
            return
        async with self._feedback.panel(
            interaction, self, "Looking up word…", current=lambda: not self._completed,
        ) as admitted:
            if not admitted:
                return
            context = context_for_interaction(self.context, interaction)
            preview = await self.container.get(LookupExecutor).run(
                context.user_id,
                confirm_dictionary_match_for_request,
                self.container,
                context,
                self.confirmation,
                use_suggested=use_suggested,
            )
            session_id, sessions = create_selective_add_session(
                self.container,
                context,
                preview,
            )
            display = display_for_request(self.container, self.context)
            await edit_discord_payload(
                interaction.message.edit,
                selective_preview_payload(preview, display=display), display=display,
                view=SelectiveAddPreviewView(
                    session_id,
                    sessions=sessions,
                    container=self.container,
                    context=context,
                ),
            )
            self._completed = True
            self.stop()

    @discord.ui.button(
        label="Use Suggested Form",
        style=CardButtonStyle.FORWARD,
    )
    async def use_suggested(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._show_preview(interaction, use_suggested=True)

    @discord.ui.button(
        label="Keep Exact Input",
        style=CardButtonStyle.SECONDARY,
    )
    async def keep_exact(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        await self._show_preview(interaction, use_suggested=False)

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER)
    async def cancel(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        del button
        if not await self.interaction_check(interaction) or not await self._feedback.available(interaction):
            return
        if self._completed:
            await interaction.response.send_message("This panel is no longer current.", ephemeral=True)
            return
        self._completed = True
        self.stop()
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="Canceled.",
            embeds=[],
            view=self,
        )
