"""Tests for revisioned Discord word-audio controls."""

from __future__ import annotations
from anki_builder_app.audio.editing import AudioEditContext
from anki_builder_app.audio.voices import CHINESE_VOICES
from tests.helpers.audio_editing import audio_editor

import asyncio
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import discord
from anki_builder_app.concurrency.config import ProviderWorkConfig
from anki_builder_app.concurrency.execution import ProviderExecutor

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.editing.models import (
    WordAudioPreview,
    WordAudioUnavailableError,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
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
from anki_builder_app.interfaces.discord.edit_sessions.word_audio import (
    WordAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_word_audio import (
    WordAudioModal,
    WordAudioPreviewView,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class WordAudioCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_edge_modal_uses_spoken_text_and_rejects_voice_changed_after_open(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            session_id, sessions, state = _session()
            from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
            scope = callback_scope({EditNoteQueryService: editor.word.query, EditWordAudioService: editor.word,
                                    ChineseDisplayFormatter: ChineseDisplayFormatter("simplified", "zh")})

            def modal():
                return WordAudioModal(
                    session_id, _Message(), sessions=sessions,
                    word_sessions=_word_sessions(sessions), callback_scope=scope,
                    presenter=DiscordMessagePresenter(), view_factory=_ViewFactory(),
                )

            form = modal()
            self.assertEqual(form.title, "Edit Spoken Text")
            self.assertIn("A4", form.pinyin_input.placeholder)
            self.assertEqual(form.pinyin_input.default, state.fields["Traditional"])
            _set_text(form.pinyin_input, "航")
            interaction = _Interaction(user_id=123)
            await form.on_submit(interaction)
            message = interaction.followup.messages[0]
            self.assertIn(CHINESE_VOICES[0].label, message["content"])
            self.assertIn("not the card text or pinyin", message["content"])
            self.assertIn("Chinese, English and codes such as A4", message["content"])
            self.assertIn("listen to the preview before saving", message["content"])
            self.assertEqual(message["view"].preview.anki_field_updates, ())
            self.assertEqual(editor.index.mock_calls + editor.repository.mock_calls, [])
            await message["view"].on_timeout()
            message["view"].stop()
            form.stop()

            stale = modal()
            _set_text(stale.pinyin_input, "航")
            replacement = audio_editor(directory, CHINESE_VOICES[1])
            scope.container.dependencies[EditWordAudioService] = replacement.word
            denied = _Interaction(user_id=123)
            await stale.on_submit(denied)
            self.assertIn("voice changed", denied.followup.messages[0]["content"])
            self.assertEqual(replacement.edge.mock_calls + replacement.index.mock_calls, [])
            stale.stop()

    async def test_identical_sessions_survive_other_timeout_or_discard_and_missing_save_is_actionable(self):
        for cleanup in ("timeout", "discard"):
            with self.subTest(cleanup=cleanup), TemporaryDirectory() as directory:
                editor = audio_editor(directory, CHINESE_VOICES[0])
                views = []
                for _ in range(2):
                    session_id, sessions, state = _session()
                    form = WordAudioModal(
                        session_id, _Message(), sessions=sessions,
                        word_sessions=_word_sessions(sessions),
                        callback_scope=callback_scope({EditNoteQueryService: editor.word.query, EditWordAudioService: editor.word}),
                        presenter=DiscordMessagePresenter(), view_factory=_ViewFactory(),
                    )
                    _set_text(form.pinyin_input, "航")
                    interaction = _Interaction(user_id=123)
                    await form.on_submit(interaction)
                    views.append(interaction.followup.messages[0]["view"])
                    form.stop()
                first, second = views
                if cleanup == "timeout":
                    await second.on_timeout()
                else:
                    await _button(second, "Discard").callback(_Interaction(user_id=123))
                self.assertTrue(first.preview.audio_path.is_file())
                if cleanup == "discard":
                    first.preview.audio_path.unlink()
                saved_path = first.preview.audio_path
                save = _Interaction(user_id=123)
                await _button(first, "Save").callback(save)
                if cleanup == "discard":
                    self.assertIn("Generate a new preview before saving", save.followup.messages[0]["content"])
                    self.assertEqual(editor.repository.mock_calls, [])
                    await first.on_timeout()
                else:
                    editor.repository.store_media_path.assert_called_once_with(saved_path)
                    self.assertEqual(editor.edge.synthesize_to_mp3.call_count, 1)
                self.assertFalse(saved_path.parent.exists())
                for view in views:
                    view.stop()

    async def test_cancel_during_synthesis_finishes_preview_ownership_before_returning(self) -> None:
        provider = ProviderExecutor(ProviderWorkConfig(1, 1, 1, 1))
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        with TemporaryDirectory() as directory:
            runtime = _Runtime(Path(directory))
            create = runtime.create_preview

            def blocked_create(*args, **kwargs):
                loop.call_soon_threadsafe(started.set)
                if not release.wait(timeout=5):
                    raise TimeoutError("test synthesis was not released")
                return create(*args, **kwargs)

            runtime.create_preview = blocked_create
            session_id, sessions, _state = _session()
            modal = _modal(session_id, sessions, runtime)
            modal.callback_scope.container.dependencies[ProviderExecutor] = provider
            _set_text(modal.pinyin_input, "pin1")
            interaction = _Interaction(user_id=123)
            task = asyncio.create_task(modal.on_submit(interaction))
            try:
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
                await provider.aclose()
            view = interaction.followup.messages[0]["view"]
            self.assertTrue(view.preview.audio_path.is_file())
            self.assertEqual(runtime.saved, [])
            # The owned preview remains discardable, not an orphaned media file.
            path = view.preview.audio_path
            await _button(view, "Discard").callback(_Interaction(user_id=123))
            self.assertFalse(path.exists())
            view.stop()


class _Runtime:
    edit_context = AudioEditContext("zh", None)
    def __init__(self, media_dir: Path) -> None:
        self.media_dir = media_dir
        self.template = ChineseVocabTemplate()
        self.create_error: Exception | None = None
        self.save_error: Exception | None = None
        self.created: list[str] = []
        self.saved: list[WordAudioPreview] = []
        self.discarded: list[WordAudioPreview] = []
        self.sync_state = PostWriteSyncState.SYNCHRONIZED

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def format_edit_card(self, state: NoteEditState) -> str:
        return f"rendered:{state.note_id}"

    def create_preview(
        self,
        state: NoteEditState,
        pronunciation_text: str,
        *,
        context: AudioEditContext,
    ) -> WordAudioPreview:
        if self.create_error is not None:
            raise self.create_error
        self.created.append(pronunciation_text)
        path = self.media_dir / f"word-{len(self.created)}.mp3"
        path.write_bytes(b"audio")
        return WordAudioPreview(
            pronunciation_input=pronunciation_text,
            display_pronunciation=f"display:{pronunciation_text}",
            tts_input=f"tts:{pronunciation_text}",
            anki_field_updates=(("Pinyin", f"display:{pronunciation_text}"),),
            audio_field=f"[sound:{path.name}]",
            audio_path=path,
            original_audio_field=state.fields.get("Audio", ""),
        )

    def save_preview(
        self,
        state: NoteEditState,
        preview: WordAudioPreview,
        *,
        mutation_identity,
    ) -> EditMutationResult:
        if self.save_error is not None:
            raise self.save_error
        updates = {
            "Pinyin": dict(preview.anki_field_updates)["Pinyin"],
            "Audio": preview.audio_field,
        }
        state.fields.update(updates)
        self.saved.append(preview)
        return _edit_result(updates, mutation_identity, self.sync_state)

    def discard_preview(
        self,
        preview: WordAudioPreview,
        *,
        protected_paths: tuple[Path, ...] = (),
    ) -> None:
        self.discarded.append(preview)
        if preview.audio_path in protected_paths:
            return
        if preview.audio_path.exists():
            preview.audio_path.unlink()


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
        self.deferred = False

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def defer(self, **kwargs) -> None:
        self.deferred = True


class _Followup:
    def __init__(self, *, error: Exception | None = None, before_send=None) -> None:
        self.error = error
        self.before_send = before_send
        self.messages: list[dict[str, object]] = []
        self.delivered = _Message()

    async def send(self, content: str, **kwargs):
        try:
            if self.before_send is not None:
                self.before_send()
            if self.error is not None:
                raise self.error
            self.messages.append({"content": content, **kwargs})
            return self.delivered
        finally:
            attachment = kwargs.get("file")
            if attachment is not None:
                attachment.close()


class _Interaction:
    def __init__(
        self,
        user_id: int,
        *,
        guild_id: int | None = 456,
        followup_error: Exception | None = None,
        before_followup_send=None,
    ) -> None:
        self.id = 1002
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.response = _Response()
        self.followup = _Followup(
            error=followup_error,
            before_send=before_followup_send,
        )

    async def edit_original_response(self, **kwargs):
        self.response.edits.append(kwargs)


class _ViewFactory:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        self.calls.append(session_id)
        if self.error is not None:
            raise self.error
        view = discord.ui.View()
        view.session_id = session_id
        return view


class EditWordAudioControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.to_thread = patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            _immediate_to_thread,
        )
        self.to_thread.start()
        self.addCleanup(self.to_thread.stop)

    async def test_legacy_edit_cards_import_path_is_not_preserved(self) -> None:
        self.assertFalse(hasattr(edit_cards, "AudioPreviewView"))
        self.assertFalse(hasattr(edit_cards, "WordAudioModal"))

    async def test_modal_validates_input_and_reports_creation_failures(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            modal = _modal(session_id, sessions, runtime)

            _set_text(modal.pinyin_input, " ")
            empty = _Interaction(user_id=123)
            await modal.on_submit(empty)
            self.assertEqual(
                empty.followup.messages[0]["content"],
                "Pronunciation cannot be empty.",
            )

            _set_text(modal.pinyin_input, "pin1")
            runtime.create_error = WordAudioUnavailableError("Synthesis produced no output.")
            unavailable = _Interaction(user_id=123)
            await modal.on_submit(unavailable)
            self.assertEqual(
                unavailable.followup.messages[0]["content"],
                "Synthesis produced no output.",
            )

            runtime.create_error = RuntimeError("tts failed")
            failed = _Interaction(user_id=123)
            await modal.on_submit(failed)
            self.assertEqual(
                failed.followup.messages[0]["content"],
                "Audio could not be generated. Please try again.",
            )

    async def test_modal_versions_drafts_and_cleans_superseded_audio(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            first_modal = _modal(session_id, sessions, runtime)
            _set_text(first_modal.pinyin_input, "pin1")
            first = _Interaction(user_id=123)
            await first_modal.on_submit(first)

            first_view = first.followup.messages[0]["view"]
            self.assertIsInstance(first_view, WordAudioPreviewView)
            self.assertIn("Input: `pin1` -> `display:pin1` -> `tts:pin1`", first.followup.messages[0]["content"])
            first_path = first_view.preview.audio_path
            self.assertTrue(first_path.exists())

            second_modal = _modal(session_id, sessions, runtime)
            _set_text(second_modal.pinyin_input, "pin2")
            second = _Interaction(user_id=123)
            await second_modal.on_submit(second)

            second_view = second.followup.messages[0]["view"]
            self.assertEqual(second_view.preview_revision, 2)
            self.assertFalse(first_path.exists())
            self.assertEqual(runtime.discarded[0].pronunciation_input, "pin1")

            stale = _Interaction(user_id=123)
            await _button(first_view, "Discard").callback(stale)
            self.assertEqual(stale.response.messages, [])
            self.assertEqual(stale.followup.messages, [])
            self.assertIsNone(first.followup.delivered.edits[-1]["view"])
            self.assertIn("expired", first.followup.delivered.edits[-1]["content"])
            self.assertEqual(second.followup.delivered.edits, [])
            stale_save = _Interaction(user_id=123)
            await _button(first_view, "Save").callback(stale_save)
            self.assertEqual(
                stale_save.response.messages[0]["content"],
                "This word-audio preview is no longer current.",
            )
            second_view.stop()

    async def test_save_claim_persists_and_refreshes_through_explicit_factory(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, state = _session()
            runtime = _Runtime(Path(temp_dir))
            edit_message = _Message()
            factory = _ViewFactory()
            modal = _modal(
                session_id,
                sessions,
                runtime,
                edit_message=edit_message,
                factory=factory,
            )
            _set_text(modal.pinyin_input, "pin1")
            created = _Interaction(user_id=123)
            await modal.on_submit(created)
            view = created.followup.messages[0]["view"]

            wrong = _Interaction(user_id=999)
            await _button(view, "Save").callback(wrong)
            self.assertEqual(wrong.response.messages[0]["content"], "Not your session.")

            owner = _Interaction(user_id=123)
            await _button(view, "Save").callback(owner)

            self.assertEqual(len(runtime.saved), 1)
            self.assertEqual(state.fields["Audio"], "[sound:word-1.mp3]")
            self.assertIsNone(sessions.get(session_id).word_preview)
            self.assertEqual(factory.calls, [session_id])
            self.assertEqual(edit_message.edits[0]["content"], "Edit card: trad")
            self.assertEqual(
                owner.followup.messages[-1]["content"],
                "Saved.\n"
                "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
            )
            self.assertTrue(all(child.disabled for child in view.children))
            edit_message.edits[0]["view"].stop()

    async def test_save_failure_releases_claim_and_refresh_failure_is_nonfatal(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            modal = _modal(
                session_id,
                sessions,
                runtime,
                edit_message=_Message(error=RuntimeError("message gone")),
                factory=_ViewFactory(error=RuntimeError("factory failed")),
            )
            _set_text(modal.pinyin_input, "pin1")
            created = _Interaction(user_id=123)
            await modal.on_submit(created)
            view = created.followup.messages[0]["view"]

            runtime.save_error = RuntimeError("write failed")
            failed = _Interaction(user_id=123)
            await _button(view, "Save").callback(failed)
            self.assertEqual(
                failed.followup.messages[0]["content"],
                "The card operation could not finish. Review the current result before retrying.",
            )
            self.assertFalse(
                _word_sessions(sessions).get(
                    session_id,
                    view.preview_revision,
                ).saving
            )

            runtime.save_error = None
            saved = _Interaction(user_id=123)
            await _button(view, "Save").callback(saved)
            self.assertEqual(
                saved.followup.messages[-1]["content"],
                "Saved.\n"
                "Card and audio synced to AnkiWeb. Sync your Anki app to download them.",
            )

    async def test_committed_save_with_pending_sync_finishes_preview(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            runtime.sync_state = PostWriteSyncState.PENDING
            modal = _modal(session_id, sessions, runtime)
            _set_text(modal.pinyin_input, "pin1")
            created = _Interaction(user_id=123)
            await modal.on_submit(created)
            view = created.followup.messages[0]["view"]

            saved = _Interaction(user_id=123)
            await _button(view, "Save").callback(saved)

            self.assertIsNone(sessions.get(session_id).word_preview)
            self.assertIn("Saved locally", saved.followup.messages[-1]["content"])
            self.assertNotIn("Anki update failed", saved.followup.messages[-1]["content"])

    async def test_discard_timeout_and_send_failure_clean_only_current_draft(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            modal = _modal(session_id, sessions, runtime)
            _set_text(modal.pinyin_input, "pin1")
            created = _Interaction(user_id=123)
            await modal.on_submit(created)
            view = created.followup.messages[0]["view"]
            path = view.preview.audio_path

            wrong = _Interaction(user_id=999)
            await _button(view, "Discard").callback(wrong)
            self.assertEqual(wrong.response.messages[0]["content"], "Not your session.")
            self.assertTrue(path.exists())

            owner = _Interaction(user_id=123)
            await _button(view, "Discard").callback(owner)
            self.assertFalse(path.exists())
            self.assertEqual(owner.response.edits[0]["content"], "Discarded.")

            timeout_modal = _modal(session_id, sessions, runtime)
            _set_text(timeout_modal.pinyin_input, "pin2")
            timeout_created = _Interaction(user_id=123)
            await timeout_modal.on_submit(timeout_created)
            timeout_view = timeout_created.followup.messages[0]["view"]
            timeout_path = timeout_view.preview.audio_path
            await timeout_view.on_timeout()
            self.assertFalse(timeout_path.exists())
            await timeout_view.on_timeout()

            missing_session_modal = _modal(session_id, sessions, runtime)
            _set_text(missing_session_modal.pinyin_input, "pin3")
            missing_created = _Interaction(user_id=123)
            await missing_session_modal.on_submit(missing_created)
            missing_view = missing_created.followup.messages[0]["view"]
            sessions.discard(session_id)
            await missing_view.on_timeout()

            replacement_id, replacement_sessions, _ = _session()
            failing_modal = _modal(replacement_id, replacement_sessions, runtime)
            _set_text(failing_modal.pinyin_input, "pin4")
            failing = _Interaction(
                user_id=123,
                followup_error=RuntimeError("send failed"),
            )
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                await failing_modal.on_submit(failing)
            self.assertIsNone(replacement_sessions.get(replacement_id).word_preview)
            self.assertFalse((Path(temp_dir) / "word-4.mp3").exists())

            raced_id, raced_sessions, _ = _session()
            raced_modal = _modal(raced_id, raced_sessions, runtime)
            _set_text(raced_modal.pinyin_input, "pin5")

            def clear_raced_draft() -> None:
                current = raced_sessions.get(raced_id).word_preview
                self.assertIsNotNone(current)
                preview = _word_sessions(raced_sessions).clear(
                    raced_id,
                    current.revision,
                )
                runtime.discard_preview(preview)

            raced = _Interaction(
                user_id=123,
                followup_error=RuntimeError("raced send failed"),
                before_followup_send=clear_raced_draft,
            )
            with self.assertRaisesRegex(RuntimeError, "raced send failed"):
                await raced_modal.on_submit(raced)

    async def test_expiry_tracks_delivered_message_and_missing_session_discard_is_quiet(self):
        with TemporaryDirectory() as directory:
            session_id, sessions, _ = _session()
            runtime = _Runtime(Path(directory))
            modal = _modal(session_id, sessions, runtime)
            _set_text(modal.pinyin_input, "pin1")
            interaction = _Interaction(user_id=123)
            await modal.on_submit(interaction)
            view = interaction.followup.messages[0]["view"]
            service = _word_sessions(sessions)
            service.begin_save(session_id, view.preview_revision)
            await view.on_timeout()
            self.assertEqual(interaction.followup.delivered.edits, [])
            service.cancel_save(session_id, view.preview_revision)
            await view.on_timeout()
            self.assertIsNone(interaction.followup.delivered.edits[-1]["view"])
            self.assertIn("expired", interaction.followup.delivered.edits[-1]["content"])
            self.assertEqual(modal.edit_message.edits, [])
            sessions.discard(session_id)
            for _ in range(3):
                stale = _Interaction(user_id=123)
                await _button(view, "Discard").callback(stale)
                self.assertEqual(stale.response.messages, [])
                self.assertEqual(stale.followup.messages, [])

    async def test_new_draft_is_rejected_while_current_preview_is_saving(self) -> None:
        with TemporaryDirectory() as temp_dir:
            session_id, sessions, _state = _session()
            runtime = _Runtime(Path(temp_dir))
            first_modal = _modal(session_id, sessions, runtime)
            _set_text(first_modal.pinyin_input, "pin1")
            first = _Interaction(user_id=123)
            await first_modal.on_submit(first)
            first_view = first.followup.messages[0]["view"]
            _word_sessions(sessions).begin_save(
                session_id,
                first_view.preview_revision,
            )

            second_modal = _modal(session_id, sessions, runtime)
            _set_text(second_modal.pinyin_input, "pin2")
            second = _Interaction(user_id=123)
            await second_modal.on_submit(second)

            self.assertEqual(
                second.followup.messages[0]["content"],
                "This word-audio preview is currently being saved.",
            )
            self.assertFalse((Path(temp_dir) / "word-2.mp3").exists())
            _word_sessions(sessions).cancel_save(
                session_id,
                first_view.preview_revision,
            )
            first_view.stop()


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
            "Audio": "[sound:old.mp3]",
        },
        template_id=template.template_id,
    )
    sessions = build_edit_session_services(id_factory=lambda: "edit").core
    session_id = sessions.create(state, user_id=123, guild_id=456)
    return session_id, sessions, state


def _modal(
    session_id,
    sessions,
    runtime,
    *,
    edit_message=None,
    factory=None,
) -> WordAudioModal:
    return WordAudioModal(
        session_id,
        edit_message or _Message(),
        sessions=sessions,
        word_sessions=_word_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=factory or _ViewFactory(),
    )


def _word_sessions(sessions: EditSessionService) -> WordAudioSessionService:
    return WordAudioSessionService(sessions.store)


def _scope(runtime: _Runtime):
    return callback_scope(
        {
            EditNoteQueryService: runtime,
            EditWordAudioService: runtime,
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
