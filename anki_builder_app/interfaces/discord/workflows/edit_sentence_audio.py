"""Discord controls for creating and revising sentence-audio previews."""

from __future__ import annotations

from anki_builder_app.interfaces.discord.workflows.sync_feedback import send_mutation_payload

from collections.abc import Callable
from dataclasses import replace
import logging
from pathlib import Path as _Path

import discord
from .action_feedback import ActionFeedback
from anki_builder_app.interfaces.discord.workflows.card_controls import CardButtonStyle
from anki_builder_app.audio.editing import AudioEditContext, SPOKEN_TEXT_HELP, SPOKEN_TEXT_PLACEHOLDER
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor

from anki_builder_app.interfaces.discord.container_access import (
    interaction_matches_owner_scope,
)

from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)
from anki_builder_app.interfaces.discord.workflows.anki_write import (
    admission_feedback,
    owned_write_callback,
    owned_interaction_write,
)
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
)
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleCandidate
from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
    SentenceAudioUnavailableError,
)
from anki_builder_app.interfaces.discord.edit_callbacks.examples import (
    EditExampleGateway,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_callbacks.sentence_audio import (
    EditSentenceAudioGateway,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import (
    EditSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
    EditSessionNotFound,
    SentencePreviewGenerationInProgressError,
    SentencePreviewNotCurrentError,
    SentencePreviewSaveInProgressError,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
)
from anki_builder_app.interfaces.discord.workflows.edit_card_navigation import (
    EditCardViewFactory,
    refresh_edit_card_message,
)
from anki_builder_app.interfaces.discord.workflows.edit_session import EditSessionBound

from .preview_message import PreviewMessage

LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SentencePreviewView - Save / Discard for example text + sentence audio
# ---------------------------------------------------------------------------


class SentenceAudioLoadingView(discord.ui.View):
    """Disabled view shown while sentence preview audio is generating."""

    def __init__(self) -> None:
        super().__init__(timeout=300)
        self.add_item(
            discord.ui.Button(
                label="Generating audio...",
                style=CardButtonStyle.SECONDARY,
                disabled=True,
            )
        )


class _SentencePreviewBound(EditSessionBound):
    """Resolve one revision-checked sentence preview from the edit session."""

    def _bind_sentence_preview(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
    ) -> None:
        self._bind_edit_session(session_id, sessions)
        self._preview_revision = preview_revision
        self._sentence_sessions = sentence_sessions

    callback_scope: DiscordEditCallbackScope
    preview_message: PreviewMessage

    def _check(self, interaction: discord.Interaction) -> bool:
        user_id = self.callback_scope.context.user_id
        return user_id is not None and interaction_matches_owner_scope(
            interaction,
            user_id=user_id,
            guild_id=self.callback_scope.context.guild_id,
        )

    async def _retire(self, content: str) -> None:
        if isinstance(self, discord.ui.View):
            for item in self.children:
                item.disabled = True
            self.stop()
        await self.preview_message.retire(self.preview_revision, content)

    async def _state_error(
        self,
        interaction: discord.Interaction,
        error: EditSessionNotFound | SentencePreviewNotCurrentError | SentencePreviewSaveInProgressError,
        *,
        deferred: bool,
        notify: bool = True,
    ) -> None:
        content = _sentence_preview_state_error_content(error)
        if notify or isinstance(error, SentencePreviewSaveInProgressError):
            send = interaction.followup.send if deferred else interaction.response.send_message
            await send(content, ephemeral=True)
        if not isinstance(error, SentencePreviewSaveInProgressError):
            await self._retire("This preview has expired. Use the newest preview.")

    @property
    def preview_revision(self) -> int:
        return self._preview_revision

    @property
    def preview(self) -> SentenceAudioPreview:
        return self._sentence_sessions.get(
            self.session_id,
            self.preview_revision,
        ).preview


class SentencePreviewView(_SentencePreviewBound, discord.ui.View):
    def __init__(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        edit_message: discord.Message,
        *,
        preview_message: PreviewMessage,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(timeout=300)
        self._feedback = ActionFeedback()
        self._bind_sentence_preview(
            session_id,
            preview_revision,
            sessions,
            sentence_sessions,
        )
        self.edit_message = edit_message
        self.preview_message = preview_message
        self.callback_scope = callback_scope
        self.sentence_audio = EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory

        if self.preview.edit_context and self.preview.edit_context.spoken_text:
            self.edit_pronunciation.label = "Edit Spoken Text"
        self.preview_message.advance(preview_revision)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self._check(interaction):
            await interaction.response.send_message("Not your session.", ephemeral=True)
            return False
        return await self._feedback.available(interaction)

    @discord.ui.button(label="Save", style=CardButtonStyle.SAVE)
    @owned_write_callback
    async def save(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if not self._check(interaction):
            await interaction.response.send_message(
                "Not your session.", ephemeral=True
            )
            return
        async with self._feedback.panel(interaction, self, "Saving…", current=lambda: self.sessions.get(self.session_id).sentence_preview_revision == self.preview_revision, completed=lambda: self.sessions.get(self.session_id).sentence_preview_revision == self.preview_revision + 1 and self.sessions.get(self.session_id).sentence_preview is None, stale_message="This sentence preview is no longer current.") as admitted:
            if not admitted:
                return

            try:
                state = self.state
                display = self.callback_scope.display()
                preview = self._sentence_sessions.begin_save(
                    self.session_id,
                    self.preview_revision,
                )
            except (
                EditSessionNotFound,
                SentencePreviewNotCurrentError,
                SentencePreviewSaveInProgressError,
            ) as exc:
                await self._state_error(interaction, exc, deferred=True)
                return
            sentence_audio = EditSentenceAudioGateway(
                self.callback_scope.container,
                replace(
                    self.callback_scope.context,
                    admission_wait_enabled=True,
                    admission_progress=admission_feedback(interaction.followup.send),
                ),
            )
            try:
                result = await self.callback_scope.container.get(
                    MutationExecutor
                ).run(
                    self.user_id,
                    sentence_audio.save_preview,
                    state,
                    preview,
                    mutation_id=interaction.id,
                )
            except EditMutationRecoveryRequiredError as exc:
                self._sentence_sessions.finish_save(
                    self.session_id,
                    self.preview_revision,
                )
                await self._retire("Saved; recovery is required. See the save result.")
                await send_mutation_payload(
                    interaction.followup.send,
                    self.presenter.edit_mutation_result(exc.result, str(exc)), display=display,
                    container=self.callback_scope.container, context=self.callback_scope.context,
                    mutation=exc.result.mutation,
                )
                return
            except Exception as e:
                log_write_failure(LOGGER, operation="example_replacement", error=e)
                self._sentence_sessions.cancel_save(
                    self.session_id,
                    self.preview_revision,
                )
                await interaction.followup.send(f"Anki update failed: {write_failure_message(e)}")
                return
            self._sentence_sessions.finish_save(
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

            await self._retire("Saved.")
            await send_mutation_payload(
                interaction.followup.send,
                self.presenter.edit_mutation_result(result, "Saved."), display=display,
                container=self.callback_scope.container, context=self.callback_scope.context,
                mutation=result.mutation,
            )

    @discord.ui.button(label="Edit Sentence", style=CardButtonStyle.SECONDARY)
    async def edit_sentence(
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
            modal = SentenceTextModal(
                self.session_id,
                self.preview_revision,
                self.preview_message,
                self.edit_message,
                sessions=self.sessions,
                sentence_sessions=self._sentence_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=self.view_factory,
            )
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            await self._state_error(interaction, exc, deferred=False)
            return
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Edit Pronunciation", style=CardButtonStyle.SECONDARY)
    async def edit_pronunciation(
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
            modal = SentencePronunciationModal(
                self.session_id,
                self.preview_revision,
                self.preview_message,
                self.edit_message,
                sessions=self.sessions,
                sentence_sessions=self._sentence_sessions,
                callback_scope=self.callback_scope,
                presenter=self.presenter,
                view_factory=self.view_factory,
            )
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            await self._state_error(interaction, exc, deferred=False)
            return
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Discard", style=CardButtonStyle.DANGER)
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
        await interaction.response.defer(thinking=False)
        try:
            preview = self._sentence_sessions.clear(
                self.session_id,
                self.preview_revision,
            )
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            await self._state_error(interaction, exc, deferred=True, notify=False)
            return
        self.sentence_audio.discard_preview(preview)

        await self._retire("Discarded.")

    async def on_timeout(self) -> None:
        """Clean up the preview file if the user never pressed Save or Discard."""
        try:
            if self.sessions.get(self.session_id).sentence_generation is not None:
                return
            preview = self._sentence_sessions.clear_if_current(
                self.session_id,
                self.preview_revision,
            )
        except EditSessionNotFound:
            preview = None
        if preview is not None:
            self.sentence_audio.discard_preview(preview)
        else:
            try:
                _ = self.preview
            except SentencePreviewSaveInProgressError:
                return
            except (EditSessionNotFound, SentencePreviewNotCurrentError):
                pass
        await self._retire("This preview has expired. Create a new preview.")


class SentenceTextModal(
    _SentencePreviewBound,
    discord.ui.Modal,
):
    def __init__(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        preview_message: PreviewMessage,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(title="Edit Example Sentence")
        self._submitting = False
        self._bind_sentence_preview(
            session_id,
            preview_revision,
            sessions,
            sentence_sessions,
        )
        self.preview_message = preview_message
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.sentence_audio = EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        self.sentence_input = discord.ui.TextInput(
            label="Example sentence",
            style=discord.TextStyle.paragraph,
            default=self.preview.sentence_text[:800],
            placeholder="Edit the selected example sentence...",
            required=True,
            max_length=800,
        )
        self.add_item(self.sentence_input)

    @owned_write_callback
    async def on_submit(self, interaction: discord.Interaction) -> None:
        await _submit_sentence_audio(self, interaction)

    async def _submit_preview(self, interaction: discord.Interaction, claim: int) -> bool | None:

        text = self.sentence_input.value.strip()
        if not text:
            await interaction.followup.send("Example cannot be empty.", ephemeral=True)
            return None

        try:
            preview = self.preview
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            await self._state_error(interaction, exc, deferred=True)
            return None
        try:
            updated = await self.callback_scope.container.get(ProviderExecutor).run(
                self.user_id,
                self.sentence_audio.replace_text,
                self.state,
                preview,
                text,
            )
        except SentenceAudioUnavailableError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return None
        except Exception as e:
            await interaction.followup.send(f"Synthesis failed: {e}", ephemeral=True)
            return None
        try:
            previous, current = self._sentence_sessions.finish_generation(
                self.session_id,
                claim,
                updated,
            )
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            self.sentence_audio.discard_preview(updated)
            await self._state_error(interaction, exc, deferred=True)
            return None
        assert previous is not None
        self.sentence_audio.discard_preview(
            previous.preview,
            protected_paths=(current.preview.audio_path,),
        )
        view = SentencePreviewView(
            self.session_id,
            current.revision,
            self.edit_message,
            preview_message=self.preview_message,
            sessions=self.sessions,
            sentence_sessions=self._sentence_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )

        preview_message_updated = True
        try:
            rendered = await _edit_sentence_audio_preview_ready(
                self.preview_message,
                sentence_text=text,
                source=current.preview.example_source,
                sent_path=current.preview.audio_path,
                view=view,
            )
            if not rendered:
                await self._state_error(interaction, SentencePreviewNotCurrentError("Preview delivery was superseded"), deferred=True)
                return None
        except Exception:
            preview_message_updated = False

        if preview_message_updated:
            await interaction.followup.send(
                "Preview sentence audio with edited example:",
                ephemeral=False,
            )
        else:
            attachment = discord.File(current.preview.audio_path)
            try:
                await self.preview_message.send_replacement(
                    current.revision,
                    interaction.followup.send,
                    "Preview sentence audio with edited example:",
                    ephemeral=False,
                    file=attachment,
                    view=view,
                )
            except Exception:
                _discard_current_sentence_preview(
                    self._sentence_sessions,
                    self.sentence_audio,
                    self.session_id,
                    current.revision,
                )
                raise
            finally:
                attachment.close()
        return True


class SentencePronunciationModal(
    _SentencePreviewBound,
    discord.ui.Modal,
):
    def __init__(
        self,
        session_id: EditSessionId,
        preview_revision: int,
        preview_message: PreviewMessage,
        edit_message: discord.Message,
        *,
        sessions: EditSessionService,
        sentence_sessions: SentenceAudioSessionService,
        callback_scope: DiscordEditCallbackScope,
        presenter: DiscordMessagePresenter,
        view_factory: EditCardViewFactory,
    ) -> None:
        super().__init__(title="Edit Sentence Pronunciation")
        self._submitting = False
        self._bind_sentence_preview(
            session_id,
            preview_revision,
            sessions,
            sentence_sessions,
        )
        self.preview_message = preview_message
        self.edit_message = edit_message
        self.callback_scope = callback_scope
        self.sentence_audio = EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        )
        self.presenter = presenter
        self.view_factory = view_factory
        self.audio_context = self.sentence_audio.edit_context
        self.pronunciation_input = discord.ui.TextInput(
            label=("Text for your selected voice to read" if self.audio_context.spoken_text
                   else "Pronunciation-only TTS input"),
            style=discord.TextStyle.paragraph,
            default=self.preview.pronunciation_text,
            placeholder=(SPOKEN_TEXT_PLACEHOLDER if self.audio_context.spoken_text
                         else "Keep the sentence, replacing tricky words with tone-number pinyin."),
            required=True,
            max_length=500,
        )
        if self.audio_context.spoken_text:
            self.title = "Edit Spoken Text"
        if self.preview.edit_context != self.audio_context:
            self.pronunciation_input.default = self.preview.sentence_text
        self.add_item(self.pronunciation_input)

    @owned_write_callback
    async def on_submit(self, interaction: discord.Interaction) -> None:
        await _submit_sentence_audio(self, interaction)

    async def _submit_preview(self, interaction: discord.Interaction, claim: int) -> bool | None:
        pronunciation_text = self.pronunciation_input.value.strip()
        try:
            preview = self.preview
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            await self._state_error(interaction, exc, deferred=True)
            return None
        try:
            updated = await self.callback_scope.container.get(ProviderExecutor).run(
                self.user_id,
                self.sentence_audio.replace_pronunciation,
                preview,
                pronunciation_text,
                context=self.audio_context,
            )
        except ValueError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return None
        except SentenceAudioUnavailableError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return None
        except Exception as e:
            await interaction.followup.send(f"Synthesis failed: {e}", ephemeral=True)
            return None
        try:
            previous, current = self._sentence_sessions.finish_generation(
                self.session_id,
                claim,
                updated,
            )
        except (
            EditSessionNotFound,
            SentencePreviewNotCurrentError,
            SentencePreviewSaveInProgressError,
        ) as exc:
            self.sentence_audio.discard_preview(updated)
            await self._state_error(interaction, exc, deferred=True)
            return None
        assert previous is not None
        self.sentence_audio.discard_preview(
            previous.preview,
            protected_paths=(current.preview.audio_path,),
        )
        view = SentencePreviewView(
            self.session_id,
            current.revision,
            self.edit_message,
            preview_message=self.preview_message,
            sessions=self.sessions,
            sentence_sessions=self._sentence_sessions,
            callback_scope=self.callback_scope,
            presenter=self.presenter,
            view_factory=self.view_factory,
        )

        preview_message_updated = True
        try:
            rendered = await self.preview_message.edit(
                current.revision,
                content=sentence_preview_content(
                    current.preview.sentence_text,
                    current.preview.example_source,
                    pronunciation_text,
                    context=updated.edit_context,
                    display=self.callback_scope.display(),
                ),
                attachments=[],
                view=view,
            )
            if not rendered:
                await self._state_error(interaction, SentencePreviewNotCurrentError("Preview delivery was superseded"), deferred=True)
                return None
        except Exception:
            preview_message_updated = False

        attachment = discord.File(current.preview.audio_path)
        try:
            content = self.callback_scope.display().text(
                    f"Voice: {self.audio_context.voice_label}\n"
                    f"Spoken text: `{updated.pronunciation_text}`\n{SPOKEN_TEXT_HELP}"
                    if self.audio_context.spoken_text else
                    "Preview sentence audio with pronunciation override:"
                )
            if preview_message_updated:
                await interaction.followup.send(content, file=attachment)
            else:
                await self.preview_message.send_replacement(
                    current.revision, interaction.followup.send, content,
                    file=attachment, view=view,
                )
        except Exception:
            if not preview_message_updated:
                _discard_current_sentence_preview(
                    self._sentence_sessions,
                    self.sentence_audio,
                    self.session_id,
                    current.revision,
                )
            raise
        finally:
            attachment.close()
        return True



def sentence_preview_content(
    sentence_text: str,
    source: str,
    pronunciation_text: str | None = None,
    *,
    context: AudioEditContext | None = None,
    display: ChineseDisplayFormatter | None = None,
) -> str:
    lines = [f"Preview sentence audio:\n> {sentence_text}", f"Source: `{source}`"]
    if context and context.spoken_text:
        lines.extend([
            f"Voice: {context.voice_label}",
            f"Spoken text: `{pronunciation_text or sentence_text}`", SPOKEN_TEXT_HELP,
        ])
    elif pronunciation_text and pronunciation_text != sentence_text:
        lines.append(f"Pronunciation override: `{pronunciation_text}`")
    content = "\n".join(lines)
    return display.text(content) if display else content


def _sentence_preview_status_content(
    sentence_text: str, source: str, status: str,
    *, display: ChineseDisplayFormatter | None = None,
) -> str:
    return f"{sentence_preview_content(sentence_text, source, display=display)}\n{status}"


async def _restore_sentence_preview_controls(owner: SentenceTextModal | SentencePronunciationModal) -> None:
    """Restore the retained draft after failed synthesis, including its timeout."""
    session = owner.sessions.get(owner.session_id)
    if session.sentence_generation is not None or session.sentence_preview_revision != owner.preview_revision:
        return
    view = SentencePreviewView(
        owner.session_id, owner.preview_revision, owner.edit_message,
        preview_message=owner.preview_message, sessions=owner.sessions,
        sentence_sessions=owner._sentence_sessions, callback_scope=owner.callback_scope,
        presenter=owner.presenter, view_factory=owner.view_factory,
    )
    try:
        await owner.preview_message.edit(owner.preview_revision, view=view)
    except Exception:
        view.stop()
        LOGGER.warning("Retained sentence preview controls could not be restored")


def _sentence_preview_state_error_content(
    error: EditSessionNotFound | SentencePreviewNotCurrentError | SentencePreviewSaveInProgressError,
) -> str:
    if isinstance(error, SentencePreviewGenerationInProgressError):
        return "Sentence audio is being generated. Please wait."
    if isinstance(error, SentencePreviewSaveInProgressError):
        return "This sentence preview is being saved."
    return "This sentence preview is no longer current."


async def _send_sentence_audio_loading_preview(
    interaction: discord.Interaction,
    *,
    sentence_text: str,
    source: str,
    display: ChineseDisplayFormatter,
    ephemeral: bool = False,
) -> discord.WebhookMessage:
    return await interaction.followup.send(
        _sentence_preview_status_content(
            sentence_text, source, "Generating sentence audio...", display=display,
        ),
        view=SentenceAudioLoadingView(),
        ephemeral=ephemeral,
        wait=True,
    )


async def _edit_sentence_audio_preview_failure(
    message: discord.Message,
    failure_text: str,
) -> None:
    await message.edit(content=failure_text, attachments=[], view=None)


async def _edit_sentence_audio_preview_ready(
    message: PreviewMessage,
    *,
    sentence_text: str,
    source: str,
    sent_path: _Path,
    view: SentencePreviewView,
) -> bool:
    file = discord.File(sent_path)
    try:
        return await message.edit(
            view.preview_revision,
            content=sentence_preview_content(
                sentence_text, source, view.preview.pronunciation_text,
                context=view.preview.edit_context,
                display=view.callback_scope.display(),
            ),
            attachments=[file],
            view=view,
        )
    finally:
        file.close()


async def create_sentence_audio_preview(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    sentence_text: str,
    source_label: str,
    example_source: str,
    example_flag: str,
    edit_message: discord.Message,
    sessions: EditSessionService,
    sentence_sessions: SentenceAudioSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
    ephemeral: bool = False,
) -> SentencePreviewView | None:
    """Create, store, and publish one initial sentence-audio preview."""

    state = sessions.get(session_id).state
    return await _run_sentence_audio_preview_creation(
        interaction,
        session_id=session_id,
        sentence_text=sentence_text,
        source_label=source_label,
        create_preview=lambda: EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        ).create_preview(
            state,
            sentence_text,
            example_source=example_source,
            example_flag=example_flag,
        ),
        edit_message=edit_message,
        sessions=sessions,
        sentence_sessions=sentence_sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=view_factory,
        ephemeral=ephemeral,
    )


async def create_candidate_sentence_audio_preview(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    candidate: EditExampleCandidate,
    edit_message: discord.Message,
    sessions: EditSessionService,
    sentence_sessions: SentenceAudioSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
    ephemeral: bool = False,
) -> SentencePreviewView | None:
    """Create and publish sentence audio for one typed picker candidate."""

    state = sessions.get(session_id).state
    source_label = candidate.source or EditExampleGateway(
        callback_scope.container,
        callback_scope.context,
    ).source_label(candidate.source_filter)
    return await _run_sentence_audio_preview_creation(
        interaction,
        session_id=session_id,
        sentence_text=candidate.text,
        source_label=source_label,
        create_preview=lambda: EditSentenceAudioGateway(
            callback_scope.container,
            callback_scope.context,
        ).create_candidate_preview(
            state,
            candidate,
        ),
        edit_message=edit_message,
        sessions=sessions,
        sentence_sessions=sentence_sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=view_factory,
        ephemeral=ephemeral,
    )


@owned_interaction_write
async def _run_sentence_audio_preview_creation(
    interaction: discord.Interaction,
    *,
    session_id: EditSessionId,
    sentence_text: str,
    source_label: str,
    create_preview: Callable[[], SentenceAudioPreview],
    edit_message: discord.Message,
    sessions: EditSessionService,
    sentence_sessions: SentenceAudioSessionService,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    view_factory: EditCardViewFactory,
    ephemeral: bool,
) -> SentencePreviewView | None:
    """Publish loading, failure, and ready states around preview creation."""

    try:
        claim = sentence_sessions.begin_generation(session_id)
    except (EditSessionNotFound, SentencePreviewNotCurrentError, SentencePreviewSaveInProgressError) as exc:
        await interaction.followup.send(_sentence_preview_state_error_content(exc), ephemeral=True)
        return None
    try:
        preview_message = await _send_sentence_audio_loading_preview(
            interaction,
            sentence_text=sentence_text,
            source=source_label,
            display=callback_scope.display(),
            ephemeral=ephemeral,
        )
        try:
            preview = await callback_scope.container.get(ProviderExecutor).run(
                callback_scope.context.user_id, create_preview,
            )
        except SentenceAudioUnavailableError as exc:
            await _edit_sentence_audio_preview_failure(preview_message, str(exc))
            return None
        except Exception as exc:
            await _edit_sentence_audio_preview_failure(
                preview_message,
                f"Synthesis failed: {exc}",
            )
            return None

        try:
            previous, current = sentence_sessions.finish_generation(session_id, claim, preview)
        except (EditSessionNotFound, SentencePreviewNotCurrentError, SentencePreviewSaveInProgressError) as exc:
            EditSentenceAudioGateway(
                callback_scope.container,
                callback_scope.context,
            ).discard_preview(preview)
            await _edit_sentence_audio_preview_failure(
                preview_message,
                _sentence_preview_state_error_content(exc),
            )
            return None
        if previous is not None:
            EditSentenceAudioGateway(
                callback_scope.container,
                callback_scope.context,
            ).discard_preview(
                previous.preview,
                protected_paths=(current.preview.audio_path,),
            )
        view = SentencePreviewView(
            session_id,
            current.revision,
            edit_message,
            preview_message=PreviewMessage(preview_message, current.revision),
            sessions=sessions,
            sentence_sessions=sentence_sessions,
            callback_scope=callback_scope,
            presenter=presenter,
            view_factory=view_factory,
        )
        try:
            rendered = await _edit_sentence_audio_preview_ready(
                view.preview_message,
                sentence_text=preview.sentence_text,
                source=source_label,
                sent_path=preview.audio_path,
                view=view,
            )
            if not rendered:
                view.stop()
                return None
        except Exception:
            attachment = discord.File(preview.audio_path)
            try:
                await view.preview_message.send_replacement(
                    current.revision,
                    interaction.followup.send,
                    sentence_preview_content(
                        preview.sentence_text, source_label, preview.pronunciation_text,
                        context=preview.edit_context,
                        display=callback_scope.display(),
                    ),
                    file=attachment,
                    view=view,
                    ephemeral=ephemeral,
                )
            except Exception:
                _discard_current_sentence_preview(
                    sentence_sessions,
                    EditSentenceAudioGateway(
                        callback_scope.container,
                        callback_scope.context,
                    ),
                    session_id,
                    current.revision,
                )
                raise
            finally:
                attachment.close()
        return view
    finally:
        try:
            sentence_sessions.cancel_generation(session_id, claim)
        except EditSessionNotFound:
            pass


def _discard_current_sentence_preview(
    sentence_sessions: SentenceAudioSessionService,
    sentence_audio: EditSentenceAudioGateway,
    session_id: EditSessionId,
    preview_revision: int,
) -> None:
    try:
        preview = sentence_sessions.clear_if_current(
            session_id,
            preview_revision,
        )
    except EditSessionNotFound:
        return
    if preview is not None:
        sentence_audio.discard_preview(preview)


async def _submit_sentence_audio(
    owner: SentenceTextModal | SentencePronunciationModal, interaction: discord.Interaction,
) -> None:
    """Own admission, feedback and claim release for either sentence editor."""
    if not owner._check(interaction):
        await interaction.response.send_message("Not your session.", ephemeral=True)
        return
    if owner._submitting:
        await interaction.response.send_message("Sentence audio is already being generated. Please wait.", ephemeral=True)
        return
    try:
        claim = owner._sentence_sessions.begin_generation(owner.session_id, revision=owner.preview_revision)
    except (EditSessionNotFound, SentencePreviewNotCurrentError, SentencePreviewSaveInProgressError) as exc:
        await owner._state_error(interaction, exc, deferred=False)
        return
    owner._submitting = True
    delivered = False
    acknowledged = False
    try:
        await interaction.response.send_message("Generating sentence audio preview…", ephemeral=True)
        acknowledged = True
        try:
            await owner.preview_message.edit(owner.preview_revision, view=SentenceAudioLoadingView())
        except Exception:
            LOGGER.warning("Sentence preview progress could not update its message")
        delivered = bool(await owner._submit_preview(interaction, claim))
    finally:
        try:
            if acknowledged:
                await interaction.edit_original_response(content=(
                    "Sentence audio preview ready. Nothing was saved."
                    if delivered else
                    "Sentence audio request finished. Check the preview or feedback below; nothing was saved."
                ))
        except Exception as error:
            logging.getLogger(__name__).warning("Sentence audio status unavailable (%s)", type(error).__name__)
        finally:
            owner._submitting = False
            try:
                owner._sentence_sessions.cancel_generation(owner.session_id, claim)
                if acknowledged and not delivered:
                    await _restore_sentence_preview_controls(owner)
            except (EditSessionNotFound, SentencePreviewNotCurrentError, SentencePreviewSaveInProgressError):
                pass
