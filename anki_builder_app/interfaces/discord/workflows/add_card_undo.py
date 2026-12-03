"""Session-scoped Discord undo for newly added Anki notes."""

from __future__ import annotations

from .sync_feedback import DiscordSyncFeedback, edit_mutation_payload, send_mutation_payload

from anki_builder_app.interfaces.discord.presentation.chinese import display_for_request

import asyncio
from typing import Any

import discord
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.concurrency.execution import MutationExecutor

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.models import AddUndoReceipt, AddUndoResult, UpsertSummary
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
)
from anki_builder_app.deck_content.workflows.add_card_undo import AddCardUndoWorkflow
from anki_builder_app.interfaces.discord.container_access import (
    DiscordAppContainer,
    interaction_matches_owner_scope,
    request_context_from_interaction,
)
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    DiscordSend,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.workflows.edit_note_selection import (
    send_edit_notes_response,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactoryService,
)
from anki_builder_app.interfaces.discord.workflows.request_edit_cards import (
    find_edit_notes_by_ids_and_callback_scope,
)
from anki_builder_app.study_profiles.models import StudyProfile

UNDO_ADD_TIMEOUT_SECONDS = 600


class AddCardsActionView(discord.ui.View):
    """Owner-scoped edit and rollback controls for one pure add operation."""

    def __init__(
        self,
        container: DiscordAppContainer,
        context: DiscordRequestContext,
        receipt: AddUndoReceipt,
    ) -> None:
        super().__init__(timeout=UNDO_ADD_TIMEOUT_SECONDS)
        self.container = container
        self.context = context
        self.receipt = receipt
        self.message = None
        self.sync_feedback: DiscordSyncFeedback | None = None
        self._undo_in_progress = False
        self._undone = False
        self._edit_in_progress = False
        self._edit_opened = False
        count = len(receipt.created_notes)
        self.undo_add.label = (
            "Undo New Card" if count == 1 else f"Undo {count} New Cards"
        )
        self.edit_cards.label = (
            "Edit New Card" if count == 1 else "Choose Card to Edit"
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.context.user_id is None or not interaction_matches_owner_scope(
            interaction,
            user_id=self.context.user_id,
            guild_id=self.context.guild_id,
        ):
            await interaction.response.send_message(
                "Not your add-card session.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Undo New Card", style=CardButtonStyle.DANGER)
    async def undo_add(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self._undone:
            await interaction.response.send_message(
                "This add has already been undone.",
                ephemeral=True,
            )
            return
        if self._undo_in_progress:
            await interaction.response.send_message(
                "Undo is already in progress.",
                ephemeral=True,
            )
            return
        if self._edit_in_progress:
            await interaction.response.send_message(
                "The card editor is opening.",
                ephemeral=True,
            )
            return
        self._undo_in_progress = True
        if self.sync_feedback is not None:
            await self.sync_feedback.cancel_message(interaction.message.id)
        button.disabled = True
        button.label = "Undoing..."
        self.edit_cards.disabled = True
        await interaction.response.edit_message(view=self)
        context = _receipt_context(self.context, interaction, self.receipt.profile_id)
        try:
            result = await self.container.get(MutationExecutor).run(
                context.user_id,
                _undo_add_for_request,
                self.container,
                context,
                self.receipt,
            )
        except MutationRecoveryRequiredError as exc:
            self._undone = True
            self._undo_in_progress = False
            button.disabled = True
            button.label = "Recovery Required"
            self.edit_cards.disabled = True
            self.edit_cards.label = "Edit Unavailable"
            await interaction.message.edit(view=self)
            await interaction.followup.send(str(exc), ephemeral=True)
            self.stop()
            return
        except Exception as exc:
            self._undo_in_progress = False
            button.disabled = False
            count = len(self.receipt.created_notes)
            button.label = (
                "Undo New Card" if count == 1 else f"Undo {count} New Cards"
            )
            self.edit_cards.disabled = self._edit_opened
            await interaction.message.edit(view=self)
            await interaction.followup.send(f"Undo failed: {exc}", ephemeral=True)
            return

        self._undone = True
        self._undo_in_progress = False
        button.label = "Undone"
        self.edit_cards.disabled = True
        self.edit_cards.label = "Edit Unavailable"
        presenter = self.container.get(DiscordMessagePresenter)
        await edit_mutation_payload(
            interaction.message.edit,
            presenter.add_cards_undo_summary(result), display=display_for_request(self.container, self.context),
            view=self, container=self.container, context=context, mutation=result.mutation,
        )
        self.stop()

    @discord.ui.button(label="Edit New Card", style=CardButtonStyle.SECONDARY)
    async def edit_cards(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self._undone:
            await interaction.response.send_message(
                "This add has already been undone.",
                ephemeral=True,
            )
            return
        if self._undo_in_progress:
            await interaction.response.send_message(
                "Undo is already in progress.",
                ephemeral=True,
            )
            return
        if self._edit_opened:
            await interaction.response.send_message(
                "The card editor is already open.",
                ephemeral=True,
            )
            return
        if self._edit_in_progress:
            await interaction.response.send_message(
                "The card editor is already opening.",
                ephemeral=True,
            )
            return

        self._edit_in_progress = True
        button.disabled = True
        button.label = "Opening Editor..."
        self.undo_add.disabled = True
        await interaction.response.edit_message(view=self)
        context = _receipt_context(self.context, interaction, self.receipt.profile_id)
        note_ids = tuple(created.note_id for created in self.receipt.created_notes)
        try:
            notes, callback_scope = await asyncio.to_thread(
                find_edit_notes_by_ids_and_callback_scope,
                self.container,
                context,
                note_ids,
            )
            if not notes:
                raise RuntimeError("the newly added card no longer exists")
            if context.user_id is None:
                raise RuntimeError("the add-card session has no Discord user")
            presenter = self.container.get(DiscordMessagePresenter)
            sessions = self.container.get(EditSessionService)
            view_factory = self.container.get(EditCardViewFactoryService)
            await send_edit_notes_response(
                interaction.followup.send,
                notes=notes,
                selection_term="this add",
                user_id=context.user_id,
                guild_id=context.guild_id,
                sessions=sessions,
                callback_scope=callback_scope,
                presenter=presenter,
                view_factory=view_factory,
            )
        except Exception as exc:
            self._edit_in_progress = False
            button.disabled = False
            count = len(self.receipt.created_notes)
            button.label = (
                "Edit New Card" if count == 1 else "Choose Card to Edit"
            )
            self.undo_add.disabled = False
            await interaction.message.edit(view=self)
            await interaction.followup.send(
                f"Open editor failed: {exc}",
                ephemeral=True,
            )
            return

        self._edit_in_progress = False
        self._edit_opened = True
        button.label = "Editor Opened"
        self.undo_add.disabled = False
        await interaction.message.edit(view=self)

    async def on_timeout(self) -> None:
        if self._undone:
            return
        self.undo_add.disabled = True
        self.undo_add.label = "Undo Expired"
        self.edit_cards.disabled = True
        if not self._edit_opened:
            self.edit_cards.label = "Edit Expired"
        edit = getattr(self.message, "edit", None)
        if callable(edit):
            await edit(view=self)


async def send_add_cards_summary_with_actions(
    send: DiscordSend,
    *,
    presenter: DiscordMessagePresenter,
    summary: UpsertSummary,
    container: DiscordAppContainer,
    context: DiscordRequestContext,
) -> Any:
    """Send an add summary with exact-note edit and rollback controls."""

    view = (
        AddCardsActionView(container, context, summary.undo_receipt)
        if summary.undo_receipt is not None
        else None
    )
    sent = await send_mutation_payload(
        send,
        presenter.add_cards_summary(summary), display=display_for_request(container, context),
        view=view, container=container, context=context, mutation=summary.mutation,
    )
    if view is not None:
        view.message = sent
        if summary.mutation.sync.sync_job_id:
            view.sync_feedback = container.get(DiscordSyncFeedback)
    return sent


def _undo_add_for_request(
    container: DiscordAppContainer,
    context: DiscordRequestContext,
    receipt: AddUndoReceipt,
) -> AddUndoResult:
    if context.user_id is None:
        raise ValueError("Cannot undo cards without a Discord user id.")
    with container({DiscordRequestContext: context}) as request_container:
        policy = request_container.get(AnkiAccessPolicy)
        profile = request_container.get(StudyProfile)
        policy.ensure_can_write(context=context, profile=profile)
        workflow = request_container.get(AddCardUndoWorkflow)
        return workflow.undo(receipt)


def _receipt_context(
    base_context: DiscordRequestContext,
    interaction: discord.Interaction,
    profile_id: str,
) -> DiscordRequestContext:
    current = request_context_from_interaction(interaction, profile_id=profile_id)
    return DiscordRequestContext(
        user_id=current.user_id or base_context.user_id,
        guild_id=current.guild_id or base_context.guild_id,
        channel_id=current.channel_id or base_context.channel_id,
        profile_id=profile_id,
        request_id=current.request_id,
        operation_name="add_card_undo",
    )
