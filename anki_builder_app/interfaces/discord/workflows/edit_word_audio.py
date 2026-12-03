"""Discord controls for replacing an existing card's word audio."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

import discord
import logging
from anki_builder_app.interfaces.anki_write_errors import write_failure_message
from .action_feedback import ActionFeedback
from .preview_message import PreviewMessage
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.audio.editing import SPOKEN_TEXT_HELP, SPOKEN_TEXT_PLACEHOLDER
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.interfaces.discord.workflows.anki_write import owned_write_callback

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    WordAudioPreview,
    WordAudioUnavailableError,
)
from anki_builder_app.interfaces.discord.edit_callbacks.note_query import (
    EditNoteQueryGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.word_audio import (
    EditWordAudioGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    WordPreviewNotCurrentError,
    WordPreviewSaveInProgressError,
)
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_presentation import (
    state_display_term,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound


class _WordPreviewBound(EditSessionBound):
    """Resolve one revision-checked word-audio draft from an edit session."""

    def _bind_word_preview(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        sessions: EditSessionService,
        word_sessions: WordAudioSessionService,
    ) -> None:
        self._bind_edit_session(session_id, sessions)
        self._preview_revision = preview_revision
        self._word_sessions = word_sessions

    @property
    def preview_revision(self) -> int:
        return self._preview_revision

    @property
    def preview(self) -> WordAudioPreview:
        return self._word_sessions.get(
            self.session_id,
            self.preview_revision,
        ).preview


class WordAudioPreviewView(_WordPreviewBound, discord.ui.View):
    """Save or discard one current word-audio draft."""

    def __init__(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        word_sessions: WordAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._feedback = ActionFeedback()
        self.preview_message: PreviewMessage | None = None
        self._bind_word_preview(
            session_id,
            preview_revision,
            sessions,
            word_sessions,
        )
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.word_audio = EditWordAudioGateway(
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
        user_id = self.callback_scope.context.user_id
        return user_id is not None and interaction_matches_owner_scope(
            interaction,
            user_id=user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    @discord.ui.button(label="Save", style=CardButtonStyle.SAVE)
    @owned_write_callback
    async def save(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        async with self._feedback.panel(interaction, self, "Saving…", current=lambda: self.sessions.get(self.session_id).word_preview_revision == self.preview_revision, completed=lambda: self.sessions.get(self.session_id).word_preview_revision == self.preview_revision + 1 and self.sessions.get(self.session_id).word_preview is None, stale_message="This word-audio preview is no longer current.") as admitted:
            if not admitted:
                return
            display = self.callback_scope.display()
            try:
                preview = self._word_sessions.begin_save(
                    self.session_id,
                    self.preview_revision,
                )
            except (WordPreviewNotCurrentError, WordPreviewSaveInProgressError) as exc:
                await interaction.followup.send(_word_preview_state_error_content(exc), ephemeral=True)
                return
            try:
                result = await self.callback_scope.container.get(
                    MutationExecutor
                ).run(
                    self.user_id,
                    self.word_audio.save_preview,
                    self.state,
                    preview,
                    mutation_id=interaction.id,
                )
            except EditMutationRecoveryRequiredError as exc:
                self._word_sessions.finish_save(
                    self.session_id,
                    self.preview_revision,
                )
                for item in self.children:
                    item.disabled = True
                self.stop()
                await interaction.message.edit(view=self)
                await send_mutation_payload(
                    interaction.followup.send,
                    self.presenter.edit_mutation_result(exc.result, str(exc)), display=display,
                    container=self.callback_scope.container, context=self.callback_scope.context,
                    mutation=exc.result.mutation,
                )
                return
            except Exception as exc:
                logging.getLogger(__name__).warning("Edit action failed (%s)", type(exc).__name__)
                self._word_sessions.cancel_save(
                    self.session_id,
                    self.preview_revision,
                )
                await interaction.followup.send(write_failure_message(exc))
                return
            self._word_sessions.finish_save(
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
                self.presenter.edit_mutation_result(result, "Saved."), display=display,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=result.mutation,
            )

    @discord.ui.button(label="Discard", style=CardButtonStyle.DANGER)
    async def discard(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        try:
            preview = self._word_sessions.clear(
                self.session_id,
                self.preview_revision,
            )
        except WordPreviewSaveInProgressError as exc:
            await interaction.response.send_message(_word_preview_state_error_content(exc), ephemeral=True)
            return
        except (EditSessionNotFound, WordPreviewNotCurrentError):
            await interaction.response.defer()
            if self.preview_message is None:
                self.preview_message = PreviewMessage(interaction.message, self.preview_revision)
            await self._retire("This preview has expired. Create a new preview.")
            return
        self.word_audio.discard_preview(preview)
        self.stop()
        await interaction.response.edit_message(content="Discarded.", view=None)

    async def _retire(self, content: str) -> None:
        self.stop()
        if self.preview_message is not None:
            await self.preview_message.retire(self.preview_revision, content)

    async def on_timeout(self) -> None:
        try:
            current = self.sessions.get(self.session_id).word_preview
            if current is not None and current.revision == self.preview_revision and current.saving:
                return
            preview = self._word_sessions.clear_if_current(self.session_id, self.preview_revision)
        except EditSessionNotFound:
            preview = None
        if preview is not None:
            self.word_audio.discard_preview(preview)
        await self._retire("This preview has expired. Create a new preview.")


class WordAudioModal(EditSessionBound, discord.ui.Modal):
    """Collect a pronunciation and create a revisioned word-audio draft."""

    def __init__(
        self,
        session_id: EditSessionId,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        word_sessions: WordAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(title="Redo Word Audio")
        self._bind_edit_session(session_id, sessions)
        self.edit_message = edit_message
        self.word_sessions = word_sessions
        self.callback_scope = callback_scope
        self.word_audio = EditWordAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.query = EditNoteQueryGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.audio_context = self.word_audio.edit_context
        self.pinyin_input = discord.ui.TextInput(
            label=("Text for your selected voice to read" if self.audio_context.spoken_text
                   else "Pinyin with tone numbers (e.g. zha4 yan4)"),
            placeholder=(SPOKEN_TEXT_PLACEHOLDER if self.audio_context.spoken_text
                         else "zha4 yan4"),
            required=True, max_length=100,
        )
        self.add_item(self.pinyin_input)
        if self.audio_context.spoken_text:
            self.title = "Edit Spoken Text"
            self.pinyin_input.default = state_display_term(
                self.state,
                self.query.card_template_for_state(self.state),
            )
        self._submitting = False
        self._submitted = False
        self.presenter = presenter
        self.view_factory = view_factory

    @owned_write_callback
    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction_matches_owner_scope(interaction, user_id=self.user_id, guild_id=self.callback_scope.context.guild_id):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return
        if self._submitting or self._submitted:
            await interaction.response.send_message("This audio preview was already requested. Use the current preview when it is ready.", ephemeral=True)
            return
        self._submitting = True
        try:
            await interaction.response.send_message("Generating word audio preview…", ephemeral=True)
            pronunciation = self.pinyin_input.value.strip()
            if not pronunciation:
                await interaction.followup.send(
                    "Spoken text cannot be empty." if self.audio_context.spoken_text
                    else "Pronunciation cannot be empty."
                )
                return
            try:
                preview = await self.callback_scope.container.get(ProviderExecutor).run(
                    self.user_id,
                    self.word_audio.create_preview,
                    self.state,
                    pronunciation,
                    context=self.audio_context,
                )
            except (WordAudioUnavailableError, ValueError) as exc:
                await interaction.followup.send(str(exc))
                return
            except Exception as exc:
                logging.getLogger(__name__).warning("Word preview failed (%s)", type(exc).__name__)
                await interaction.followup.send("Audio could not be generated. Please try again.", ephemeral=True)
                return
            try:
                previous, current = self.word_sessions.set(
                    self.session_id,
                    preview,
                )
            except WordPreviewSaveInProgressError as exc:
                self.word_audio.discard_preview(preview)
                await interaction.followup.send(_word_preview_state_error_content(exc), ephemeral=True)
                return
            if previous is not None:
                self.word_audio.discard_preview(
                    previous.preview,
                    protected_paths=(current.preview.audio_path,),
                )
            view = WordAudioPreviewView(
                self.session_id,
                current.revision,
                self.edit_message,
                sessions=self.sessions,
                word_sessions=self.word_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=self.view_factory,
            )
            term = state_display_term(
                self.state,
                self.query.card_template_for_state(self.state),
                display=self.callback_scope.display(),
            )
            attachment = discord.File(preview.audio_path)
            description = (
                f"Voice: {self.audio_context.voice_label}\n"
                f"Spoken text: `{preview.tts_input}`\n{SPOKEN_TEXT_HELP}"
                if self.audio_context.spoken_text else
                f"Input: `{preview.pronunciation_input}` -> "
                f"`{preview.display_pronunciation}` -> `{preview.tts_input}`"
            )
            try:
                message = await interaction.followup.send(
                    self.callback_scope.display().text(
                        f"Preview word audio for **{term}**\n{description}"
                    ),
                    file=attachment,
                    view=view,
                    wait=True,
                )
                view.preview_message = PreviewMessage(message, current.revision)
                self._submitted = True
            except Exception:
                cleared = self.word_sessions.clear_if_current(
                    self.session_id,
                    current.revision,
                )
                if cleared is not None:
                    self.word_audio.discard_preview(cleared)
                raise
            finally:
                attachment.close()
        finally:
            try:
                await interaction.edit_original_response(content="Audio preview ready. Nothing was saved." if self._submitted else "No audio preview was created. Check the result before trying again.")
            except discord.HTTPException:
                logging.getLogger(__name__).info("Word preview progress could not be updated")
            finally:
                self._submitting = False


def _word_preview_state_error_content(exc: Exception) -> str:
    if isinstance(exc, WordPreviewSaveInProgressError):
        return "This word-audio preview is currently being saved."
    return "This word-audio preview is no longer current."
