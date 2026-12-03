"""Discord controls for rebuilding one existing card."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

import asyncio

import discord
from functools import partial
from .preview_message import PreviewMessage
import logging
from anki_builder_app.interfaces.anki_write_errors import write_failure_message
from .anki_write import owned_write_callback
from .action_feedback import ActionFeedback, show_working
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle

from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_interaction_write

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.sense_split import is_strict_sense_key
from anki_builder_app.deck_content.workflows.rebuild import ensure_rebuild_supported
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildRecoveryRequiredError,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    RebuildSelectionState,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.rebuild import (
    EditRebuildGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.selective_sense import (
    SelectiveSenseCallbackGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionKindError,
    EditSessionNotFound,
    RebuildPreviewGenerationInProgressError,
    RebuildPreviewNotCurrentError,
    RebuildPreviewSaveInProgressError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
    send_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import (
    EditSessionBound,
    RebuildSessionBound,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_card_presentation import (
    rebuild_preview_files,
    rebuild_preview_lines,
    rebuild_split_prompt_payload,
    should_prompt_rebuild_split,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation import (
    DefaultRebuildSplitNavigator,
)


class RebuildSplitPromptView(RebuildSessionBound, discord.ui.View):
    """Prompt shown before migrating an unsplit card into split siblings."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=600)
        self._bind_rebuild_session(session_id, sessions, rebuild_sessions)
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self._feedback = ActionFeedback()
        self._selection_revision = sessions.get(session_id).rebuild_selection_revision
        self.presenter = presenter
        self.view_factory = view_factory

    def _check(self, interaction: discord.Interaction) -> bool:
        user_id = self.callback_scope.context.user_id
        return user_id is not None and interaction_matches_owner_scope(
            interaction,
            user_id=user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    def _current(self) -> bool:
        try:
            session = self.sessions.get(self.session_id)
            return not self.is_finished() and session.rebuild is not None and session.rebuild_selection_revision == self._selection_revision
        except EditSessionNotFound:
            return False

    @discord.ui.button(label="Split by meaning", style=CardButtonStyle.FORWARD)
    async def choose_senses(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=False
            )
            return
        if not self._current():
            await interaction.response.send_message("This panel is no longer current.", ephemeral=True)
            return
        if not await self._feedback.available(interaction):
            return
        if self.sessions.get(self.session_id).rebuild_generation is not None:
            await interaction.response.send_message("Preparing card preview. Please wait.", ephemeral=True)
            return
        navigator = DefaultRebuildSplitNavigator(
            self.session_id,
            self.edit_message,
            sessions=self.sessions,
            rebuild_sessions=self._rebuild_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )
        view = navigator.sense_selection_view()
        await interaction.response.edit_message(
            content=view.current_content(),
            embeds=[],
            view=view,
        )

    @discord.ui.button(label="Keep meanings together", style=CardButtonStyle.SECONDARY)
    @owned_write_callback
    async def rebuild_unsplit(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=False
            )
            return
        try:
            claim = self._rebuild_sessions.begin_generation(self.session_id, selection_revision=self._selection_revision)
        except (EditSessionNotFound, EditSessionKindError):
            await interaction.response.send_message("These rebuild choices changed or are busy. Use the current controls.", ephemeral=True)
            return
        try:
            async with self._feedback.panel(interaction, self, "Preparing card preview…", current=self._current) as admitted:
                if not admitted:
                    return
                await send_rebuild_preview(
                    interaction, word=self.word, session_id=self.session_id,
                    sessions=self.sessions, rebuild_sessions=self._rebuild_sessions,
                    callback_scope=self.callback_scope, presenter=self.presenter,
                    edit_message=self.edit_message, allow_split_prompt=False,
                    view_factory=self.view_factory, generation_claim=claim,
                )
                if self.sessions.get(self.session_id).rebuild is None:
                    await interaction.message.edit(content="Card preview ready. Review it below; nothing was saved.", embeds=[], view=None)
                    self.stop()
        finally:
            try:
                self._rebuild_sessions.cancel_generation(self.session_id, claim)
            except EditSessionNotFound:
                pass

    @discord.ui.button(label="Cancel", style=CardButtonStyle.DANGER)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=False
            )
            return
        if not self._current():
            await interaction.response.send_message("This panel is no longer current.", ephemeral=True)
            return
        if not await self._feedback.available(interaction):
            return
        try:
            self._rebuild_sessions.clear_selection(self.session_id)
        except EditSessionKindError:
            await interaction.response.send_message("Preparing card preview. Please wait.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(
            content="Canceled.", embeds=[], view=None
        )


class _RebuildPreviewBound(EditSessionBound):
    """Resolve one revision-checked rebuild preview from the edit session."""

    def _bind_rebuild_preview(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
    ) -> None:
        self._bind_edit_session(session_id, sessions)
        self._preview_revision = preview_revision
        self._rebuild_sessions = rebuild_sessions

    @property
    def preview_revision(self) -> int:
        return self._preview_revision


class RebuildConfirmView(_RebuildPreviewBound, discord.ui.View):
    def __init__(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        rebuild_sessions: RebuildSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._feedback = ActionFeedback()
        self.preview_message: PreviewMessage | None = None
        self._bind_rebuild_preview(
            session_id,
            preview_revision,
            sessions,
            rebuild_sessions,
        )
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.rebuild_service = EditRebuildGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        self.preserve_definition = False
        self.add_item(RebuildDefinitionChoice(self))

    def _check(self, interaction: discord.Interaction) -> bool:
        return interaction_matches_owner_scope(
            interaction,
            user_id=self.user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    async def _save_preview(
        self,
        interaction: discord.Interaction,
        *,
        preserve_definition: bool,
        success_message: str,
    ) -> None:
        async with self._feedback.panel(
            interaction, self, "Saving rebuilt card…",
            current=lambda: self.sessions.get(self.session_id).rebuild_preview_revision == self.preview_revision,
            stale_message="This rebuild preview is no longer current.",
            completed=lambda: self.sessions.get(self.session_id).rebuild_preview_revision == self.preview_revision + 1 and self.sessions.get(self.session_id).rebuild_preview is None,
        ) as admitted:
            if not admitted:
                return
            display = self.callback_scope.display()
            try:
                preview = self._rebuild_sessions.begin_preview_save(
                    self.session_id,
                    self.preview_revision,
                )
            except (
                RebuildPreviewNotCurrentError,
                RebuildPreviewSaveInProgressError,
            ) as exc:
                await interaction.followup.send(
                    _rebuild_preview_state_error_content(exc),
                    ephemeral=True,
                )
                return
            try:
                result = await self.callback_scope.container.get(
                    MutationExecutor
                ).run(
                    self.user_id,
                    self.rebuild_service.save_preview,
                    self.state,
                    preview,
                    preserve_definition=preserve_definition,
                    mutation_id=interaction.id,
                )
            except EditRebuildRecoveryRequiredError as exc:
                self._rebuild_sessions.finish_preview_save(
                    self.session_id,
                    self.preview_revision,
                )
                for item in self.children:
                    item.disabled = True
                self.stop()
                await send_mutation_payload(
                    interaction.followup.send,
                    self.presenter.edit_mutation_result(exc.result, str(exc)), display=display,
                    container=self.callback_scope.container, context=self.callback_scope.context,
                    mutation=exc.result.mutation,
                )
                return
            except Exception as exc:
                logging.getLogger(__name__).warning("Edit action failed (%s)", type(exc).__name__)
                try:
                    self._rebuild_sessions.cancel_preview_save(
                        self.session_id,
                        self.preview_revision,
                    )
                except (EditSessionNotFound, RebuildPreviewNotCurrentError):
                    pass
                await interaction.followup.send(write_failure_message(exc))
                return

            self._rebuild_sessions.finish_preview_save(
                self.session_id,
                self.preview_revision,
            )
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

            for item in self.children:
                item.disabled = True
            self.stop()
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.edit_mutation_result(result, success_message), display=display,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=result.mutation,
            )

    @discord.ui.button(label="Save", style=CardButtonStyle.SAVE)
    @owned_write_callback
    async def save(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=False
            )
            return
        await self._save_preview(
            interaction,
            preserve_definition=self.preserve_definition,
            success_message="Card rebuilt; definition preserved." if self.preserve_definition else "Card rebuilt.",
        )

    @discord.ui.button(label="Discard", style=CardButtonStyle.DANGER)
    @owned_write_callback
    async def discard(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=True
            )
            return

        try:
            preview = self._rebuild_sessions.clear_preview(
                self.session_id,
                self.preview_revision,
            )
        except (
            RebuildPreviewNotCurrentError,
            RebuildPreviewSaveInProgressError,
        ) as exc:
            await interaction.response.send_message(
                _rebuild_preview_state_error_content(exc),
                ephemeral=True,
            )
            return
        try:
            await show_working(interaction, "Discarding preview…")
        finally:
            try:
                await asyncio.to_thread(self.rebuild_service.discard_preview, preview)
            finally:
                for item in self.children:
                    item.disabled = True
                self.stop()
        await interaction.message.edit(content="Discarded.", view=self)

    async def on_timeout(self) -> None:
        try:
            session = self.sessions.get(self.session_id)
            current = session.rebuild_preview
            if session.rebuild_generation is not None or (current is not None and current.revision == self.preview_revision and current.saving):
                return
            preview = self._rebuild_sessions.clear_preview_if_current(self.session_id, self.preview_revision)
        except EditSessionNotFound:
            preview = None
        if preview is not None:
            await asyncio.to_thread(self.rebuild_service.discard_preview, preview)
        self.stop()
        if self.preview_message is not None:
            await self.preview_message.retire(self.preview_revision, "This preview has expired. Create a new preview.")


def _rebuild_preview_state_error_content(exc: Exception) -> str:
    if isinstance(exc, RebuildPreviewGenerationInProgressError):
        return "A card preview is being prepared. Please wait."
    if isinstance(exc, RebuildPreviewSaveInProgressError):
        return "This rebuild preview is already being saved."
    return "This rebuild preview is no longer current."


@owned_interaction_write
async def send_rebuild_preview(
    interaction: discord.Interaction,
    word: str,
    session_id: EditSessionId,
    *,
    sessions: EditSessionService,
    rebuild_sessions: RebuildSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
    edit_message: discord.Message | None = None,
    allow_split_prompt: bool = True,
    generation_claim: int | None = None,
) -> None:
    """Send a rebuild preview with save/discard controls."""
    try:
        claim = generation_claim if generation_claim is not None else rebuild_sessions.begin_generation(session_id)
        if sessions.get(session_id).rebuild_generation != claim:
            raise RebuildPreviewNotCurrentError("Preparation is no longer current")
    except (EditSessionNotFound, EditSessionKindError):
        await interaction.followup.send("A card preview is being prepared or saved. Please wait.", ephemeral=True)
        return
    try:
        state = sessions.get(session_id).state
        query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        rebuild_service = EditRebuildGateway(
            callback_scope.container,
            callback_scope.context,
        )
        selective_sense = SelectiveSenseCallbackGateway(
            callback_scope.container,
            callback_scope.context,
        )
        template = query.card_template_for_state(state)
        values = query.template_values(state)
        try:
            ensure_rebuild_supported(template)
        except ValueError as exc:
            await interaction.followup.send(str(exc))
            return
        if edit_message is None:
            edit_message = await interaction.original_response()
        display = callback_scope.display()
        if allow_split_prompt and not is_strict_sense_key(state.note_key):
            progress = await interaction.followup.send("Preparing card preview…", wait=True)
            try:
                split_preview = await callback_scope.container.get(LookupExecutor).run(
                    callback_scope.context.user_id,
                    selective_sense.build_rebuild_split_preview,
                    state,
                )
            except Exception:
                await progress.edit(content="Could not prepare the card preview. Please try Rebuild Card again.")
                return
            await progress.edit(content="Word lookup complete. Preparing rebuild choices…")
            if should_prompt_rebuild_split(state, split_preview):
                try:
                    schedule_summary = await asyncio.to_thread(
                        selective_sense.schedule_summary_for_state,
                        state,
                    )
                except Exception:
                    await progress.edit(content="Could not load the card schedule. Please try Rebuild Card again.")
                    return
                rebuild_sessions.finish_generation_selection(
                    session_id, claim,
                    RebuildSelectionState(
                        word=word,
                        schedule_summary=schedule_summary,
                        selection=SelectiveSenseSelection(split_preview),
                    ),
                )
                await send_discord_payload(
                    interaction.followup.send,
                    rebuild_split_prompt_payload(word, split_preview, schedule_summary, display=display), display=display,
                    view=RebuildSplitPromptView(
                        session_id=session_id,
                        edit_message=edit_message,
                        sessions=sessions,
                        rebuild_sessions=rebuild_sessions,
                        callback_scope=callback_scope,
                        presenter=presenter,
                        view_factory=view_factory,
                    ),
                )
                await progress.edit(content="Rebuild choices ready. Nothing was saved.")
                return
            await progress.edit(content="Word lookup complete. Preparing audio below…")
        await send_discord_payload(
            interaction.followup.send,
            presenter.rebuild_started(
                term=word,
                part_of_speech=values.part_of_speech,
            ), display=display,
        )
        try:
            preview = await callback_scope.container.get(ProviderExecutor).run(
                callback_scope.context.user_id,
                rebuild_service.create_preview,
                state,
            )
        except Exception as exc:
            await interaction.followup.send(f"Recreation failed: {exc}")
            return

        try:
            previous, current = rebuild_sessions.finish_generation(session_id, claim, preview)
        except (EditSessionNotFound, RebuildPreviewNotCurrentError, RebuildPreviewSaveInProgressError):
            await asyncio.to_thread(rebuild_service.discard_preview, preview)
            await interaction.followup.send(
                "This rebuild changed or expired. Use the current controls.", ephemeral=True,
            )
            return
        if previous is not None:
            await asyncio.to_thread(
                rebuild_service.discard_preview,
                previous.preview,
                protected_paths=current.preview.media_paths,
            )

        preview_lines = rebuild_preview_lines(word, state, current.preview, template)
        files = rebuild_preview_files(current.preview)
        view = RebuildConfirmView(
            session_id=session_id, preview_revision=current.revision, edit_message=edit_message,
            sessions=sessions, rebuild_sessions=rebuild_sessions, callback_scope=callback_scope,
            presenter=presenter, view_factory=view_factory,
        )
        try:
            message = await send_discord_payload(
                partial(interaction.followup.send, wait=True),
                presenter.rebuild_preview(term=word, preview_lines=preview_lines), display=display,
                files=files, view=view,
            )
            view.preview_message = PreviewMessage(message, current.revision)
        except Exception:
            cleared = rebuild_sessions.clear_preview_if_current(
                session_id,
                current.revision,
            )
            if cleared is not None:
                await asyncio.to_thread(rebuild_service.discard_preview, cleared)
            raise
    finally:
        try:
            rebuild_sessions.cancel_generation(session_id, claim)
        except EditSessionNotFound:
            pass


class RebuildDefinitionChoice(discord.ui.Select):
    def __init__(self, owner: RebuildConfirmView) -> None:
        super().__init__(placeholder="Definition to save", row=1, options=[
            discord.SelectOption(label="Use rebuilt definition", value="rebuilt", default=True),
            discord.SelectOption(label="Keep current definition", value="current"),
        ])
        self.owner = owner

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            if not self.owner._check(interaction):
                await interaction.response.send_message("Not your session.", ephemeral=True)
                return
            preview = self.owner._rebuild_sessions.get_preview(self.owner.session_id, self.owner.preview_revision)
            if preview.saving:
                raise RebuildPreviewSaveInProgressError("Save in progress")
        except (EditSessionNotFound, RebuildPreviewNotCurrentError, RebuildPreviewSaveInProgressError):
            await interaction.response.send_message("This rebuild preview is no longer current or is being saved.", ephemeral=True)
            return
        self.owner.preserve_definition = self.values[0] == "current"
        for option in self.options:
            option.default = option.value == self.values[0]
        await interaction.response.edit_message(view=self.owner)
