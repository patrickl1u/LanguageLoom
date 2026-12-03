"""Tests for revisioned Discord sentence-audio controls."""

from __future__ import annotations
from anki_builder_app.audio.editing import AudioEditContext
from anki_builder_app.audio.voices import CHINESE_VOICES

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import discord

from anki_builder_app.interfaces.discord.workflows.preview_message import PreviewMessage

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.edit_examples import EditExampleCandidate
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    InvalidSentencePronunciationError,
    SentenceAudioPreview,
    SentenceAudioUnavailableError,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.mutation_results import (
    EditMutationResult,
    MutationCommitState,
    MutationResult,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_sentence_audio import (
    SentenceAudioLoadingView,
    SentencePreviewView,
    SentencePronunciationModal,
    SentenceTextModal,
    create_candidate_sentence_audio_preview,
    create_sentence_audio_preview,
    sentence_preview_content,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    edit_context = AudioEditContext("zh", None)
    def __init__(self, media_dir: Path) -> None:
        self.media_dir = media_dir
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.template = ChineseVocabTemplate()
        self.create_error: Exception | None = None
        self.text_error: Exception | None = None
        self.pronunciation_error: Exception | None = None
        self.save_error: Exception | None = None
        self.before_text_replace = None
        self.before_pronunciation_replace = None
        self.created: list[SentenceAudioPreview] = []
        self.saved: list[SentenceAudioPreview] = []
        self.discarded: list[SentenceAudioPreview] = []
        self.candidates: list[EditExampleCandidate] = []
        self.sync_state = PostWriteSyncState.SYNCHRONIZED

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}"

    def example_source_label(self, source_filter: str) -> str:
        return f"label:{source_filter}"

    def create_preview(
        self,
        state: NoteEditState,
        sentence_text: str,
        *,
        example_source: str,
        example_flag: str = "",
    ) -> SentenceAudioPreview:
        if self.create_error is not None:
            raise self.create_error
        return self._new_preview(
            sentence_text,
            example_source=example_source,
            example_flag=example_flag,
            original_audio_field=state.fields.get("SentenceAudio", ""),
        )

    def _create_candidate_preview(
        self,
        state: NoteEditState,
        candidate: EditExampleCandidate,
    ) -> SentenceAudioPreview:
        self.candidates.append(candidate)
        return self.create_preview(
            state,
            candidate.text,
            example_source=candidate.example_source,
            example_flag=candidate.example_flag,
        )

    def replace_text(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        sentence_text: str,
    ) -> SentenceAudioPreview:
        if self.text_error is not None:
            raise self.text_error
        updated = self._new_preview(
            sentence_text,
            example_source=preview.example_source,
            example_flag=preview.example_flag,
            original_audio_field=preview.original_audio_field,
        )
        if self.before_text_replace is not None:
            self.before_text_replace()
        return updated

    def replace_pronunciation(
        self,
        preview: SentenceAudioPreview,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> SentenceAudioPreview:
        context.require_current(self.edit_context)
        if self.pronunciation_error is not None:
            raise self.pronunciation_error
        updated = self._new_preview(
            preview.sentence_text,
            pronunciation_text=pronunciation_text,
            example_source=preview.example_source,
            example_flag=preview.example_flag,
            original_audio_field=preview.original_audio_field,
        )
        if self.before_pronunciation_replace is not None:
            self.before_pronunciation_replace()
        return updated

    def save_preview(
        self,
        state: NoteEditState,
        preview: SentenceAudioPreview,
        *,
        mutation_identity,
    ) -> EditMutationResult:
        if self.save_error is not None:
            raise self.save_error
        updates = {
            "ExampleFrag": preview.example_html,
            "ExampleSource": preview.example_source,
            "ExampleFlag": preview.example_flag,
            "SentenceAudio": preview.audio_field,
        }
        state.fields.update(updates)
        self.saved.append(preview)
        return _edit_result(updates, mutation_identity, self.sync_state)

    def discard_preview(
        self,
        preview: SentenceAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self.discarded.append(preview)
        if preview.audio_path not in protected_paths and preview.audio_path.exists():
            preview.audio_path.unlink()

    def _new_preview(
        self,
        sentence_text: str,
        *,
        pronunciation_text: str | None = None,
        example_source: str = "custom",
        example_flag: str = "",
        original_audio_field: str = "",
    ) -> SentenceAudioPreview:
        path = self.media_dir / f"sentence-{len(self.created) + 1}.mp3"
        path.write_bytes(b"audio")
        preview = SentenceAudioPreview(
            sentence_text=sentence_text,
            pronunciation_text=pronunciation_text or sentence_text,
            example_html=f"<b>{sentence_text}</b>",
            example_source=example_source,
            example_flag=example_flag,
            audio_field=f"[sound:{path.name}]",
            audio_path=path,
            original_audio_field=original_audio_field,
            edit_context=self.edit_context,
        )
        self.created.append(preview)
        return preview


class _ExampleServiceFake:
    def __init__(self, runtime: _Runtime) -> None:
        self.runtime = runtime

    def source_label(self, source_filter: str) -> str:
        return f"label:{source_filter}"

    def create_sentence_audio_preview(
        self,
        state: NoteEditState,
        candidate: EditExampleCandidate,
    ) -> SentenceAudioPreview:
        return self.runtime._create_candidate_preview(state, candidate)


class _Message:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        if self.error is not None:
            raise self.error
        self.edits.append(kwargs)


class _Response:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []
        self.modals: list[discord.ui.Modal] = []
        self.deferred = False

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_modal(self, modal: discord.ui.Modal) -> None:
        self.modals.append(modal)

    async def defer(self, **kwargs) -> None:
        self.deferred = True


class _Followup:
    def __init__(
        self,
        loading_message: _Message,
        *,
        errors: list[Exception | None] | None = None,
        before_send=None,
    ) -> None:
        self.loading_message = loading_message
        self.errors = list(errors or [])
        self.before_send = before_send
        self.messages: list[dict[str, object]] = []
        self.calls = 0

    async def send(self, content: str, **kwargs):
        call = self.calls
        self.calls += 1
        if self.before_send is not None:
            self.before_send(call)
        error = self.errors[call] if call < len(self.errors) else None
        if error is not None:
            raise error
        self.messages.append({"content": content, **kwargs})
        if kwargs.get("wait"):
            return self.loading_message
        return None


class _Interaction:
    def __init__(
        self,
        user_id: int = 123,
        *,
        guild_id: int | None = 456,
        message: _Message | None = None,
        loading_message: _Message | None = None,
        followup_errors: list[Exception | None] | None = None,
        before_followup_send=None,
    ) -> None:
        self.id = 1003
        self.original_edits = []
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.message = message or _Message()
        self.response = _Response()
        self.followup = _Followup(
            loading_message or _Message(),
            errors=followup_errors,
            before_send=before_followup_send,
        )


    async def edit_original_response(self, **kwargs):
        self.original_edits.append(kwargs)


class _ViewFactory:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(session_id)
        if self.error is not None:
            raise self.error
        return discord.ui.View()


class EditSentenceAudioControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_edge_controls_show_selected_voice_and_preserve_stale_preview(self):
        with TemporaryDirectory() as directory:
            runtime = _Runtime(Path(directory))
            runtime.edit_context = AudioEditContext("zh", CHINESE_VOICES[0])
            session_id, sessions, _state = _session()
            view = _stored_view(session_id, sessions, runtime)
            original = view.preview
            self.assertEqual(view.edit_pronunciation.label, "Edit Spoken Text")
            form = _pronunciation_modal(view)
            self.assertEqual(form.title, "Edit Spoken Text")
            self.assertIn("A4", form.pronunciation_input.placeholder)
            self.assertEqual(form.pronunciation_input.default, original.sentence_text)
            self.assertIn(CHINESE_VOICES[0].label, sentence_preview_content(
                original.sentence_text, original.example_source, context=original.edit_context,
            ))
            self.assertIn("listen to the preview before saving", sentence_preview_content(
                original.sentence_text, original.example_source, context=original.edit_context,
            ))
            runtime.edit_context = AudioEditContext("zh", CHINESE_VOICES[1])
            _set_text(form.pronunciation_input, "這一航很長。")
            interaction = _Interaction(user_id=123)
            await form.on_submit(interaction)
            self.assertIn("voice changed", interaction.followup.messages[0]["content"])
            self.assertEqual(view.preview, original)
            self.assertEqual(runtime.saved, [])
            self.assertEqual(len(runtime.created), 1)
            await view.on_timeout()
            view.stop()
            form.stop()

    def setUp(self) -> None:
        self.to_thread = patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            _immediate_to_thread,
        )
        self.to_thread.start()
        self.addCleanup(self.to_thread.stop)

    async def test_preview_caption_projects_script_without_changing_source(self) -> None:
        from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter

        sentence = "我喜歡學習。"
        rendered = sentence_preview_content(
            sentence, "corpus", "xue2 xi2",
            display=ChineseDisplayFormatter("simplified", "zh"),
        )
        self.assertIn("我喜欢学习。", rendered)
        self.assertIn("xue2 xi2", rendered)
        self.assertEqual(sentence, "我喜歡學習。")
        self.assertIn(sentence, sentence_preview_content(sentence, "corpus"))

    async def test_edit_cards_does_not_preserve_sentence_compatibility_names(
        self,
    ) -> None:
        for name in (
            "SentenceAudioLoadingView",
            "SentencePreviewView",
            "SentencePronunciationModal",
            "SentenceTextModal",
            "_create_candidate_sentence_audio_preview",
            "_create_sentence_audio_preview",
            "_sentence_preview_content",
        ):
            self.assertFalse(hasattr(edit_cards, name), name)
        self.assertEqual(
            sentence_preview_content("sentence", "source"),
            "Preview sentence audio:\n> sentence\nSource: `source`",
        )
        self.assertEqual(
            sentence_preview_content("sentence", "source", "sentence"),
            "Preview sentence audio:\n> sentence\nSource: `source`",
        )
        self.assertIn(
            "Pronunciation override: `pin1`",
            sentence_preview_content("sentence", "source", "pin1"),
        )
        loading = SentenceAudioLoadingView()
        self.assertTrue(loading.children[0].disabled)
        loading.stop()

    async def test_view_authorization_save_claim_and_refresh_failure(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(
                session_id,
                sessions,
                runtime,
                factory=_ViewFactory(error=RuntimeError("factory failed")),
            )

            for label in ("Save", "Edit Sentence", "Edit Pronunciation"):
                wrong = _Interaction(user_id=999)
                await _button(view, label).callback(wrong)
                self.assertEqual(
                    wrong.response.messages[0]["content"], "Not your session."
                )

            runtime.save_error = RuntimeError("write failed")
            failed = _Interaction()
            await _button(view, "Save").callback(failed)
            self.assertEqual(
                failed.followup.messages[0]["content"],
                "Anki update failed: The card operation could not finish. "
                "Review the current result before retrying.",
            )
            self.assertFalse(
                _sentence_sessions(sessions).get(session_id, view.preview_revision).saving
            )

            runtime.save_error = None
            saved = _Interaction()
            await _button(view, "Save").callback(saved)
            self.assertEqual(
                saved.followup.messages[-1]["content"],
                "Saved.\n"
                "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
            )
            self.assertIsNone(sessions.get(session_id).sentence_preview)

    async def test_committed_save_with_pending_sync_finishes_preview(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            runtime.sync_state = PostWriteSyncState.PENDING
            view = _stored_view(session_id, sessions, runtime)

            saved = _Interaction()
            await _button(view, "Save").callback(saved)

            self.assertIsNone(sessions.get(session_id).sentence_preview)
            self.assertIn("Saved locally", saved.followup.messages[-1]["content"])
            self.assertNotIn("Anki update failed", saved.followup.messages[-1]["content"])

    async def test_canceled_example_save_keeps_revision_claim_until_completion(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            started = asyncio.Event()
            finish = asyncio.Event()

            async def wait_for_write(function, /, *args, **kwargs):
                started.set()
                await finish.wait()
                return function(*args, **kwargs)

            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                wait_for_write,
            ):
                pending = asyncio.create_task(_button(view, "Save").callback(_Interaction()))
                await started.wait()
                pending.cancel()
                duplicate = _Interaction()
                await _button(view, "Save").callback(duplicate)
                self.assertIn("Saving", duplicate.response.messages[-1]["content"])
                self.assertTrue(sessions.get(session_id).sentence_preview.saving)
                self.assertFalse(pending.done())
                finish.set()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            self.assertEqual(len(runtime.saved), 1)
            self.assertIsNone(sessions.get(session_id).sentence_preview)

    async def test_repeated_stale_discard_closes_old_message_without_channel_replies(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            old = _stored_view(session_id, sessions, runtime)
            current = _stored_view(session_id, sessions, runtime)
            current_path = current.preview.audio_path
            clicks = [_Interaction() for _ in range(5)]
            await asyncio.gather(*(_button(old, "Discard").callback(click) for click in clicks))
            for click in clicks:
                self.assertTrue(click.response.deferred)
                self.assertEqual(click.response.messages + click.followup.messages, [])
            edits = old.preview_message.message.edits
            self.assertEqual(len(edits), 1)
            self.assertIsNone(edits[0]["view"])
            self.assertTrue(current_path.exists())
            self.assertEqual(current.preview.audio_path, current_path)
            self.assertEqual(runtime.discarded, [])

    async def test_stale_click_and_timeout_do_not_disable_replacement_on_same_message(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            old = _stored_view(session_id, sessions, runtime)
            modal = _text_modal(old)
            _set_text(modal.sentence_input, "replacement")
            await modal.on_submit(_Interaction())
            message = old.preview_message.message
            replacement = message.edits[-1]["view"]
            self.assertIsInstance(replacement, SentencePreviewView)
            edit_count = len(message.edits)
            for action in ("Discard", "Save", "Edit Sentence", "Edit Pronunciation"):
                click = _Interaction()
                await _button(old, action).callback(click)
                for reply in click.response.messages + click.followup.messages:
                    self.assertTrue(reply["ephemeral"])
            await old.on_timeout()
            self.assertEqual(len(message.edits), edit_count)
            self.assertTrue(all(not child.disabled for child in replacement.children))
            self.assertTrue(replacement.preview.audio_path.exists())
            await _button(replacement, "Discard").callback(_Interaction())
            self.assertEqual(message.edits[-1]["content"], "Discarded.")

    async def test_expired_session_and_wrong_owner_remain_private(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            view = _stored_view(session_id, sessions, runtime)
            sessions.discard(session_id)
            wrong = _Interaction(user_id=999)
            await _button(view, "Discard").callback(wrong)
            self.assertTrue(wrong.response.messages[0]["ephemeral"])
            self.assertEqual(view.preview_message.message.edits, [])
            for label in ("Save", "Edit Sentence", "Edit Pronunciation", "Discard"):
                click = _Interaction()
                await _button(view, label).callback(click)
                for reply in click.response.messages + click.followup.messages:
                    self.assertTrue(reply["ephemeral"])
            self.assertEqual(len(view.preview_message.message.edits), 1)

    async def test_discard_and_timeout_preserve_an_admitted_save(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            view = _stored_view(session_id, sessions, runtime)
            path = view.preview.audio_path
            service = _sentence_sessions(sessions)
            service.begin_save(session_id, view.preview_revision)
            click = _Interaction()
            await _button(view, "Discard").callback(click)
            self.assertTrue(click.followup.messages[0]["ephemeral"])
            self.assertEqual(click.followup.messages[0]["content"], "This sentence preview is being saved.")
            await view.on_timeout()
            self.assertTrue(path.exists())
            self.assertEqual(view.preview_message.message.edits, [])
            service.cancel_save(session_id, view.preview_revision)
            await _button(view, "Save").callback(_Interaction())
            self.assertEqual(view.preview_message.message.edits[-1]["content"], "Saved.")
            self.assertTrue(path.exists())

    async def test_discard_during_replacement_delivery_cannot_close_new_controls(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        acknowledged = asyncio.Event()

        class SlowMessage(_Message):
            async def edit(self, **payload):
                if isinstance(payload.get("view"), SentencePreviewView):
                    started.set()
                    await release.wait()
                await super().edit(**payload)

        class AcknowledgingResponse(_Response):
            async def defer(self, **payload):
                await super().defer(**payload)
                acknowledged.set()

        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            old = _stored_view(session_id, sessions, runtime)
            message = SlowMessage()
            old.preview_message.message = message
            modal = _text_modal(old)
            _set_text(modal.sentence_input, "new sentence")
            rendering = asyncio.create_task(modal.on_submit(_Interaction()))
            await asyncio.wait_for(started.wait(), 1)
            click = _Interaction()
            click.response = AcknowledgingResponse()
            discarding = asyncio.create_task(_button(old, "Discard").callback(click))
            try:
                await asyncio.wait_for(acknowledged.wait(), 1)
            finally:
                release.set()
                await asyncio.gather(rendering, discarding)
            current = message.edits[-1]["view"]
            self.assertIsInstance(current, SentencePreviewView)
            self.assertTrue(current.preview.audio_path.exists())
            self.assertEqual(click.response.messages + click.followup.messages, [])
            self.assertTrue(all(not child.disabled for child in current.children))

    async def test_fallback_delivery_is_retired_by_timeout_without_losing_current_audio(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            delivered = _Message()
            interaction = _Interaction(loading_message=_Message(error=RuntimeError("edit failed")))

            def replace_delivery(call):
                if call == 1:
                    interaction.followup.loading_message = delivered

            interaction.followup.before_send = replace_delivery
            view = await _create(interaction, session_id, sessions, runtime)
            self.assertIs(view.preview_message.message, delivered)
            path = view.preview.audio_path
            await view.on_timeout()
            await view.on_timeout()
            self.assertFalse(path.exists())
            self.assertEqual(len(delivered.edits), 1)
            self.assertIsNone(delivered.edits[0]["view"])

    async def test_deleted_message_on_discard_is_terminal_without_public_fallback(self) -> None:
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            view = _stored_view(session_id, sessions, runtime)
            path = view.preview.audio_path
            message = view.preview_message.message
            message.error = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "message deleted")
            click = _Interaction()
            await _button(view, "Discard").callback(click)
            await _button(view, "Discard").callback(_Interaction())
            self.assertFalse(path.exists())
            self.assertEqual(len(runtime.discarded), 1)
            self.assertEqual(click.response.messages + click.followup.messages, [])

    async def test_view_state_conflicts_discard_and_timeout_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            _sentence_sessions(sessions).begin_save(session_id, view.preview_revision)

            saving_save = _Interaction()
            await _button(view, "Save").callback(saving_save)
            self.assertEqual(
                saving_save.followup.messages[0]["content"],
                "This sentence preview is being saved.",
            )
            for label in ("Edit Sentence", "Edit Pronunciation", "Discard"):
                saving = _Interaction()
                await _button(view, label).callback(saving)
                messages = saving.response.messages or saving.followup.messages
                self.assertEqual(
                    messages[0]["content"], "This sentence preview is being saved."
                )

            _sentence_sessions(sessions).cancel_save(session_id, view.preview_revision)
            wrong = _Interaction(user_id=999)
            await _button(view, "Discard").callback(wrong)
            self.assertEqual(wrong.response.messages[0]["content"], "Not your session.")
            path = view.preview.audio_path
            owner = _Interaction()
            await _button(view, "Discard").callback(owner)
            self.assertFalse(path.exists())

            timeout_view = _stored_view(session_id, sessions, runtime)
            timeout_path = timeout_view.preview.audio_path
            await timeout_view.on_timeout()
            self.assertFalse(timeout_path.exists())
            await timeout_view.on_timeout()

            missing_view = _stored_view(session_id, sessions, runtime)
            sessions.discard(session_id)
            await missing_view.on_timeout()

    async def test_text_modal_reports_stale_and_generation_failures(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            stale = _text_modal(view)
            _set_text(stale.sentence_input, "changed")
            _sentence_sessions(sessions).set(
                session_id, runtime._new_preview("new current")
            )
            stale_interaction = _Interaction()
            await stale.on_submit(stale_interaction)
            self.assertEqual(
                stale_interaction.response.messages[0]["content"],
                "This sentence preview is no longer current.",
            )

            current = _current_view(session_id, sessions, runtime)
            failing_message = _Message(error=RuntimeError("message gone"))
            unavailable = _text_modal(current, preview_message=failing_message)
            _set_text(unavailable.sentence_input, "unavailable")
            runtime.text_error = SentenceAudioUnavailableError("no audio")
            unavailable_interaction = _Interaction()
            await unavailable.on_submit(unavailable_interaction)
            self.assertEqual(
                unavailable_interaction.followup.messages[0]["content"], "no audio"
            )

            generic = _text_modal(current, preview_message=failing_message)
            _set_text(generic.sentence_input, "failed")
            runtime.text_error = RuntimeError("tts failed")
            generic_interaction = _Interaction()
            await generic.on_submit(generic_interaction)
            self.assertEqual(
                generic_interaction.followup.messages[0]["content"],
                "Synthesis failed: tts failed",
            )

    async def test_text_modal_replacement_race_and_delivery_failure_cleanup(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            modal = _text_modal(view)
            _set_text(modal.sentence_input, "raced")
            from anki_builder_app.interfaces.discord.edit_sessions.models import SentencePreviewGenerationInProgressError
            original = view.preview
            def competing_update():
                with self.assertRaises(SentencePreviewGenerationInProgressError):
                    _sentence_sessions(sessions).set(session_id, original)
            runtime.before_text_replace = competing_update
            raced = _Interaction()
            await modal.on_submit(raced)
            self.assertEqual(
                raced.followup.messages[0]["content"],
                "Preview sentence audio with edited example:",
            )

            runtime.before_text_replace = None
            current = _current_view(session_id, sessions, runtime)
            delivery = _text_modal(
                current,
                preview_message=_Message(error=RuntimeError("edit failed")),
            )
            _set_text(delivery.sentence_input, "delivery failure")
            interaction = _Interaction(followup_errors=[RuntimeError("send failed")])
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await delivery.on_submit(interaction)
            self.assertIsNone(sessions.get(session_id).sentence_preview)

    async def test_pronunciation_modal_stale_race_and_send_failure_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            stale = _pronunciation_modal(view)
            _set_text(stale.pronunciation_input, "pin1")
            _sentence_sessions(sessions).set(
                session_id, runtime._new_preview("new current")
            )
            stale_interaction = _Interaction()
            await stale.on_submit(stale_interaction)
            self.assertEqual(
                stale_interaction.response.messages[0]["content"],
                "This sentence preview is no longer current.",
            )

            current = _current_view(session_id, sessions, runtime)
            raced = _pronunciation_modal(current)
            _set_text(raced.pronunciation_input, "pin2")
            from anki_builder_app.interfaces.discord.edit_sessions.models import SentencePreviewGenerationInProgressError
            original = current.preview
            def competing_update():
                with self.assertRaises(SentencePreviewGenerationInProgressError):
                    _sentence_sessions(sessions).set(session_id, original)
            runtime.before_pronunciation_replace = competing_update
            raced_interaction = _Interaction()
            await raced.on_submit(raced_interaction)
            self.assertIn("Preview sentence audio", raced_interaction.followup.messages[0]["content"])

            runtime.before_pronunciation_replace = None
            current = _current_view(session_id, sessions, runtime)
            reachable = _pronunciation_modal(current)
            _set_text(reachable.pronunciation_input, "pin3")
            reachable_failure = _Interaction(
                followup_errors=[RuntimeError("send failed")]
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await reachable.on_submit(reachable_failure)
            self.assertIsNotNone(sessions.get(session_id).sentence_preview)

            current = _current_view(session_id, sessions, runtime)
            unreachable = _pronunciation_modal(
                current,
                preview_message=_Message(error=RuntimeError("edit failed")),
            )
            _set_text(unreachable.pronunciation_input, "pin4")
            unreachable_failure = _Interaction(
                followup_errors=[RuntimeError("send failed")]
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await unreachable.on_submit(unreachable_failure)
            self.assertIsNone(sessions.get(session_id).sentence_preview)

    async def test_sentence_forms_acknowledge_and_reject_duplicate_synthesis(self):
        from tests.helpers.example_translations import HeldExecutor
        from anki_builder_app.concurrency.execution import ProviderExecutor
        for kind in ("text", "pronunciation"):
            with self.subTest(kind=kind), TemporaryDirectory() as temp_dir:
                session_id, sessions, _state = _session()
                runtime = _Runtime(Path(temp_dir))
                view = _stored_view(session_id, sessions, runtime)
                modal = _text_modal(view) if kind == "text" else _pronunciation_modal(view)
                _set_text(modal.sentence_input if kind == "text" else modal.pronunciation_input, "changed")
                executor = HeldExecutor()
                modal.callback_scope.container.dependencies[ProviderExecutor] = executor
                interaction = _Interaction()
                first = asyncio.create_task(modal.on_submit(interaction))
                try:
                    await executor.started.wait()
                    self.assertIn("Generating sentence audio", interaction.response.messages[0]["content"])
                    self.assertTrue(interaction.response.messages[0]["ephemeral"])
                    second = _Interaction()
                    await modal.on_submit(second)
                    self.assertIn("already being generated", second.response.messages[0]["content"])
                    self.assertTrue(second.response.messages[0]["ephemeral"])
                    self.assertEqual(len(executor.users), 1)
                finally:
                    executor.release.set()
                    await first
                self.assertIn("preview ready", interaction.original_edits[-1]["content"])

    async def test_two_forms_and_initial_picker_share_one_generation_claim(self):
        from tests.helpers.example_translations import HeldExecutor
        from anki_builder_app.concurrency.execution import ProviderExecutor
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            view = _stored_view(session_id, sessions, runtime)
            original = view.preview
            first_form, other_form = _text_modal(view), _pronunciation_modal(view)
            _set_text(first_form.sentence_input, "replacement")
            _set_text(other_form.pronunciation_input, "pin1")
            executor = HeldExecutor()
            first_form.callback_scope.container.dependencies[ProviderExecutor] = executor
            first = asyncio.create_task(first_form.on_submit(_Interaction()))
            try:
                await executor.started.wait()
                duplicate = _Interaction()
                await other_form.on_submit(duplicate)
                self.assertTrue(duplicate.response.messages[0]["ephemeral"])
                self.assertIn("being generated", duplicate.response.messages[0]["content"])
                picker = _Interaction()
                self.assertIsNone(await _create(picker, session_id, sessions, runtime))
                self.assertTrue(picker.followup.messages[0]["ephemeral"])
                discard = _Interaction()
                await _button(view, "Discard").callback(discard)
                self.assertTrue(discard.followup.messages[0]["ephemeral"])
                self.assertIs(view.preview, original)
                self.assertTrue(original.audio_path.exists())
                first.cancel()
                blocked = _Interaction()
                await other_form.on_submit(blocked)
                self.assertTrue(blocked.response.messages[0]["ephemeral"])
                self.assertEqual(len(executor.users), 1)
                self.assertFalse(executor.cancelled)
            finally:
                executor.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await first
            self.assertEqual(sessions.get(session_id).sentence_preview.preview.sentence_text, "replacement")
            self.assertIsNone(sessions.get(session_id).sentence_generation)

    async def test_failed_ack_does_not_synthesize_and_failed_generation_retains_retry(self):
        from unittest.mock import AsyncMock
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            view = _stored_view(session_id, sessions, runtime)
            original = view.preview
            modal = _text_modal(view)
            _set_text(modal.sentence_input, "replacement")
            failed_ack = _Interaction()
            failed_ack.response.send_message = AsyncMock(side_effect=RuntimeError("Discord unavailable"))
            with self.assertRaisesRegex(RuntimeError, "Discord unavailable"):
                await modal.on_submit(failed_ack)
            self.assertEqual(runtime.created, [original])
            self.assertIsNone(sessions.get(session_id).sentence_generation)
            runtime.text_error = RuntimeError("provider unavailable")
            await modal.on_submit(_Interaction())
            self.assertIs(view.preview, original)
            self.assertTrue(original.audio_path.exists())
            self.assertIsInstance(view.preview_message.message.edits[-1]["view"], SentencePreviewView)
            self.assertNotIn("attachments", view.preview_message.message.edits[-1])
            runtime.text_error = None
            await modal.on_submit(_Interaction())
            self.assertEqual(sessions.get(session_id).sentence_preview.preview.sentence_text, "replacement")

    async def test_pronunciation_modal_reports_domain_and_synthesis_errors(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            view = _stored_view(session_id, sessions, runtime)
            modal = _pronunciation_modal(view)
            _set_text(modal.pronunciation_input, "pin1")

            for error, expected in (
                (
                    InvalidSentencePronunciationError("invalid pronunciation"),
                    "invalid pronunciation",
                ),
                (SentenceAudioUnavailableError("no output"), "no output"),
                (RuntimeError("tts failed"), "Synthesis failed: tts failed"),
            ):
                runtime.pronunciation_error = error
                interaction = _Interaction()
                await modal.on_submit(interaction)
                self.assertEqual(interaction.followup.messages[0]["content"], expected)

    async def test_creation_rejects_save_claim_and_uses_candidate_source_fallback(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            current = _stored_view(session_id, sessions, runtime)
            _sentence_sessions(sessions).begin_save(session_id, current.preview_revision)
            interaction = _Interaction()
            result = await _create(interaction, session_id, sessions, runtime)
            self.assertIsNone(result)
            self.assertEqual(
                interaction.followup.messages[0]["content"],
                "This sentence preview is being saved.",
            )
            _sentence_sessions(sessions).cancel_save(session_id, current.preview_revision)

            candidate = EditExampleCandidate(
                text="candidate",
                translation="translation",
                source="",
                source_filter="llm",
                example_source="generated",
                example_flag="LLM",
            )
            candidate_interaction = _Interaction()
            candidate_view = await create_candidate_sentence_audio_preview(
                candidate_interaction,
                session_id=session_id,
                candidate=candidate,
                edit_message=_Message(),
                sessions=sessions,
                sentence_sessions=_sentence_sessions(sessions),
                callback_scope=_scope(runtime),
                presenter=DiscordMessagePresenter(),
                view_factory=_ViewFactory(),
            )
            self.assertIsInstance(candidate_view, SentencePreviewView)
            self.assertIn(
                "Source: `label:llm`",
                candidate_interaction.followup.loading_message.edits[0]["content"],
            )
            candidate_view.stop()

    async def test_creation_fallback_delivery_and_cleanup_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            fallback = _Interaction(
                loading_message=_Message(error=RuntimeError("edit failed")),
            )
            view = await _create(fallback, session_id, sessions, runtime)
            self.assertIsInstance(view, SentencePreviewView)
            self.assertEqual(len(fallback.followup.messages), 2)

            failed = _Interaction(
                loading_message=_Message(error=RuntimeError("edit failed")),
                followup_errors=[None, RuntimeError("send failed")],
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await _create(failed, session_id, sessions, runtime)
            self.assertIsNone(sessions.get(session_id).sentence_preview)

            raced_session_id, raced_sessions, _ = _session()
            raced_runtime = _Runtime(Path(temp_dir) / "raced")

            def clear_preview(call: int) -> None:
                if call != 1:
                    return
                current = raced_sessions.get(raced_session_id).sentence_preview
                self.assertIsNotNone(current)
                preview = _sentence_sessions(raced_sessions).clear(
                    raced_session_id,
                    current.revision,
                )
                raced_runtime.discard_preview(preview)

            raced = _Interaction(
                loading_message=_Message(error=RuntimeError("edit failed")),
                followup_errors=[None, RuntimeError("send failed")],
                before_followup_send=clear_preview,
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await _create(raced, raced_session_id, raced_sessions, raced_runtime)

            missing_session_id, missing_sessions, _ = _session()
            missing_runtime = _Runtime(Path(temp_dir) / "missing")

            def discard_session(call: int) -> None:
                if call == 1:
                    missing_sessions.discard(missing_session_id)

            missing = _Interaction(
                loading_message=_Message(error=RuntimeError("edit failed")),
                followup_errors=[None, RuntimeError("send failed")],
                before_followup_send=discard_session,
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await _create(
                    missing, missing_session_id, missing_sessions, missing_runtime
                )


def _session() -> tuple[str, EditSessionService, NoteEditState]:
    template = ChineseVocabTemplate()
    state = NoteEditState(
        note_id=1,
        note_key="key",
        revision="test-revision",
        fields={
            "Traditional": "trad",
            "Simplified": "simp",
            "Pinyin": "pin",
            "POS": "Verb",
            "ExampleFrag": "<b>old</b>",
            "ExampleSource": "corpus",
            "ExampleFlag": "",
            "SentenceAudio": "[sound:old.mp3]",
        },
        template_id=template.template_id,
    )
    sessions = build_edit_session_services(id_factory=lambda: "edit").core
    session_id = sessions.create(state, user_id=123, guild_id=456)
    return session_id, sessions, state


def _stored_view(
    session_id,
    sessions,
    runtime,
    *,
    factory=None,
) -> SentencePreviewView:
    _, current = _sentence_sessions(sessions).set(
        session_id,
        runtime._new_preview("sentence"),
    )
    return SentencePreviewView(
        session_id,
        current.revision,
        _Message(),
        sessions=sessions,
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=factory or _ViewFactory(),
        preview_message=PreviewMessage(_Message(), current.revision),
    )


def _current_view(session_id, sessions, runtime) -> SentencePreviewView:
    current = sessions.get(session_id).sentence_preview
    assert current is not None
    return SentencePreviewView(
        session_id,
        current.revision,
        _Message(),
        sessions=sessions,
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=_ViewFactory(),
        preview_message=PreviewMessage(_Message(), current.revision),
    )


def _text_modal(
    view: SentencePreviewView,
    *,
    preview_message: _Message | None = None,
) -> SentenceTextModal:
    return SentenceTextModal(
        view.session_id,
        view.preview_revision,
        PreviewMessage(preview_message, view.preview_revision) if preview_message is not None else view.preview_message,
        view.edit_message,
        sessions=view.sessions,
        sentence_sessions=view._sentence_sessions,
        callback_scope=view.callback_scope,
        presenter=view.presenter,
        view_factory=view.view_factory,
    )


def _pronunciation_modal(
    view: SentencePreviewView,
    *,
    preview_message: _Message | None = None,
) -> SentencePronunciationModal:
    return SentencePronunciationModal(
        view.session_id,
        view.preview_revision,
        PreviewMessage(preview_message, view.preview_revision) if preview_message is not None else view.preview_message,
        view.edit_message,
        sessions=view.sessions,
        sentence_sessions=view._sentence_sessions,
        callback_scope=view.callback_scope,
        presenter=view.presenter,
        view_factory=view.view_factory,
    )


async def _create(interaction, session_id, sessions, runtime):
    return await create_sentence_audio_preview(
        interaction,
        session_id=session_id,
        sentence_text="created sentence",
        source_label="custom",
        example_source="custom",
        example_flag="",
        edit_message=_Message(),
        sessions=sessions,
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=_ViewFactory(),
    )


def _sentence_sessions(
    sessions: EditSessionService,
) -> SentenceAudioSessionService:
    return SentenceAudioSessionService(sessions.store)


def _scope(runtime: _Runtime):
    return callback_scope(
        {
            EditNoteQueryService: runtime,
            EditSentenceAudioService: runtime,
            EditExampleService: _ExampleServiceFake(runtime),
        }
    )


def _button(view: discord.ui.View, label: str):
    return next(item for item in view.children if getattr(item, "label", None) == label)


def _set_text(text_input: discord.ui.TextInput, value: str) -> None:
    text_input._value = value


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


def _edit_result(fields, identity, sync_state) -> EditMutationResult:
    return EditMutationResult(
        fields=dict(fields),
        mutation=MutationResult(
            identity=identity,
            commit_state=MutationCommitState.COMMITTED,
            pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            sync=PostWriteSyncOutcome(sync_state),
        ),
    )


if __name__ == "__main__":
    unittest.main()
