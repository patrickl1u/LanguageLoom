"""Edge spoken-word previews preserve the card and user's selected voice."""

from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, CHINESE_VOICES
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    WordAudioUnavailableError,
)
from tests.helpers.audio_editing import audio_editor
from tests.helpers.editing_services import (
    _editing_services,
    _state,
    _word_preview,
)


class SpokenWordAudioTests(unittest.TestCase):
    def test_manual_preview_and_regeneration_explicitly_mark_origin(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            persistence = Mock()
            word = replace(editor.word, mutations=persistence)
            preview = word.create_preview(editor.state, "行", context=word.edit_context)
            word.save_preview(editor.state, preview, mutation_identity=MutationIdentity("manual-preview"))
            self.assertEqual(persistence.update_fields.call_args.kwargs["audio_origin"], "manual")
            word.regenerate(editor.state, mutation_identity=MutationIdentity("manual-regenerate"))
            self.assertEqual(persistence.update_fields.call_args.kwargs["audio_origin"], "manual")

    def test_each_edge_voice_previews_and_saves_audio_only(self):
        for preset in CHINESE_VOICES[:3]:
            with self.subTest(voice=preset.preset_id), TemporaryDirectory() as directory:
                editor = audio_editor(directory, preset)
                before = dict(editor.state.fields)
                preview = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
                self.assertEqual(preview.audio_path.read_text(), f"{preset.settings.voice}:航")
                self.assertEqual(preview.anki_field_updates, ())
                self.assertEqual(editor.state.fields, before)
                self.assertEqual(editor.repository.mock_calls, [])
                result = editor.word.save_preview(editor.state, preview, mutation_identity=MutationIdentity("save"))
                self.assertEqual(set(result.fields), {"Audio"})
                self.assertEqual(editor.state.fields, before | result.fields)
                self.assertEqual(editor.edge.synthesize_to_mp3.call_count, 1)
                self.assertEqual(editor.index.mock_calls, [])

    def test_changed_voice_and_invalid_input_fail_before_provider_or_anki(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            context = editor.word.edit_context
            for preset in (CHINESE_VOICES[1], CHINESE_INDEX_VOICE):
                other = audio_editor(directory, preset)
                with self.assertRaisesRegex(ValueError, "voice changed"):
                    other.word.create_preview(other.state, "航", context=context)
                self.assertEqual(other.edge.mock_calls + other.index.mock_calls, [])
            with self.assertRaisesRegex(ValueError, "plain spoken text"):
                editor.word.create_preview(editor.state, "hang2", context=context)
            self.assertEqual(editor.edge.mock_calls + editor.index.mock_calls + editor.repository.mock_calls, [])

    def test_concurrent_users_share_engines_without_sharing_voice_or_cache(self):
        with TemporaryDirectory() as directory:
            first = audio_editor(directory, CHINESE_VOICES[0])
            second = audio_editor(directory, CHINESE_VOICES[1], service=first.service)

            def preview(editor):
                return editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)

            with ThreadPoolExecutor(max_workers=2) as executor:
                previews = list(executor.map(preview, (first, second)))
            self.assertNotEqual(previews[0].audio_path, previews[1].audio_path)
            for editor, result in zip((first, second), previews, strict=True):
                self.assertIn(editor.facade.preset.settings.voice, result.audio_path.read_text())
                editor.word.discard_preview(result)
                self.assertFalse(result.audio_path.exists())
                self.assertEqual(editor.repository.mock_calls, [])

    def test_non_preview_custom_edits_cannot_bypass_boundary(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            with self.assertRaisesRegex(ValueError, "spoken-text preview"):
                editor.word.regenerate(editor.state, "hang2", mutation_identity=MutationIdentity("no-write"))
            self.assertEqual(editor.edge.mock_calls + editor.index.mock_calls + editor.repository.mock_calls, [])

    def test_saving_generated_preview_after_preference_change_does_not_resynthesize(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            preview = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
            changed = audio_editor(directory, CHINESE_VOICES[1])
            changed.repository.store_media_path.side_effect = lambda path: self.assertEqual(
                path.read_text(), f"{CHINESE_VOICES[0].settings.voice}:航",
            )
            changed.word.save_preview(editor.state, preview, mutation_identity=MutationIdentity("save"))
            self.assertEqual(changed.edge.mock_calls + changed.index.mock_calls, [])
            self.assertFalse(preview.audio_path.exists())

    def test_identical_previews_own_copies_and_survivor_can_save(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            first = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
            second = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
            self.assertNotEqual(first.audio_path, second.audio_path)
            self.assertEqual(first.audio_field, second.audio_field)
            self.assertEqual(first.audio_path.read_bytes(), second.audio_path.read_bytes())
            editor.word.discard_preview(second)
            self.assertTrue(first.audio_path.is_file())
            editor.word.save_preview(editor.state, first, mutation_identity=MutationIdentity("survivor"))
            editor.repository.store_media_path.assert_called_once_with(first.audio_path)
            self.assertFalse(first.audio_path.parent.exists())
            third = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
            self.assertEqual(editor.edge.synthesize_to_mp3.call_count, 1)
            editor.word.discard_preview(third)

    def test_missing_preview_cannot_write_dangling_sound_field(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            preview = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
            preview.audio_path.unlink()
            with self.assertRaisesRegex(ValueError, "Generate a new preview"):
                editor.word.save_preview(editor.state, preview, mutation_identity=MutationIdentity("missing"))
            self.assertEqual(editor.repository.mock_calls, [])
            self.assertEqual(editor.state.fields["Audio"], "")
            editor.word.discard_preview(preview)
            self.assertFalse(preview.audio_path.parent.exists())

    def test_preflight_failure_keeps_preview_for_retry_and_partial_write_retains_it(self):
        with TemporaryDirectory() as directory:
            for partial in (False, True):
                with self.subTest(partial=partial):
                    editor = audio_editor(directory, CHINESE_VOICES[0])
                    preview = editor.word.create_preview(editor.state, "航", context=editor.word.edit_context)
                    if partial:
                        editor.repository.update_note_fields_after_revision_check.side_effect = ConnectionResetError("private")
                        error = EditMutationRecoveryRequiredError
                    else:
                        editor.repository.ensure_note_revision.side_effect = ValueError("revision changed")
                        error = ValueError
                    with self.assertRaises(error):
                        editor.word.save_preview(editor.state, preview, mutation_identity=MutationIdentity("failed"))
                    self.assertTrue(preview.audio_path.is_file())
                    self.assertEqual(editor.state.fields["Audio"], "")


class WordAudioLifecycleTests(unittest.TestCase):
    def test_word_audio_preview_creation_and_save_own_the_full_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            old_path = media_dir / "old-word.mp3"
            old_path.write_bytes(b"old")
            new_path = media_dir / "new-word.mp3"
            new_path.write_bytes(b"new")
            language_pack = Mock()
            language_pack.prepare_word_audio_input.return_value = SimpleNamespace(
                display_pronunciation="display:pin1",
                tts_input="tts:pin1",
                anki_field_updates={"Pinyin": "display:pin1"},
            )
            audio_facade = Mock()
            audio_facade.synthesize_raw.return_value = (
                "[sound:new-word.mp3]",
                new_path,
            )
            repository = Mock()
            runtime = _editing_services(
                repository=repository,
                card_template=ChineseVocabTemplate(),
                language_pack=language_pack,
                audio_facade=audio_facade,
                media_dir=media_dir,
            )
            state = _state()

            preview = runtime.word_audio.create_preview(state, " pin1 ", context=runtime.word_audio.edit_context)

            self.assertEqual(preview.pronunciation_input, "pin1")
            self.assertEqual(preview.display_pronunciation, "display:pin1")
            self.assertEqual(preview.anki_field_updates, (("Pinyin", "display:pin1"),))
            self.assertEqual(preview.original_audio_field, "[sound:old-word.mp3]")
            audio_facade.synthesize_raw.assert_called_once_with("tts:pin1", media_dir)

            result = runtime.word_audio.save_preview(
                state,
                preview,
                mutation_identity=MutationIdentity("word-audio-update"),
            )
            updates = result.fields

            self.assertEqual(
                updates,
                {
                    "Pinyin": "display:pin1",
                    "Audio": "[sound:new-word.mp3]",
                },
            )
            self.assertEqual(state.fields["Audio"], "[sound:new-word.mp3]")
            self.assertTrue(old_path.exists())
            self.assertTrue(new_path.exists())
            self.assertFalse(preview.audio_path.exists())
            repository.store_media_path.assert_called_once_with(preview.audio_path)
            repository.update_note_fields_after_revision_check.assert_called_once_with(
                state.note_id,
                updates,
                expected_revision="revision-1",
            )
            self.assertEqual(repository.sync_full.call_count, 2)

    def test_word_audio_preview_rejects_missing_or_unsafe_output_and_discards_safely(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            media_dir.mkdir()
            outside_path = Path(temp_dir) / "outside.mp3"
            outside_path.write_bytes(b"outside")
            language_pack = Mock()
            language_pack.prepare_word_audio_input.return_value = SimpleNamespace(
                display_pronunciation="pin",
                tts_input="tts:pin",
                anki_field_updates={},
            )
            audio_facade = Mock()
            runtime = _editing_services(
                card_template=ChineseVocabTemplate(),
                language_pack=language_pack,
                audio_facade=audio_facade,
                media_dir=media_dir,
            )

            with self.assertRaisesRegex(ValueError, "pronunciation cannot be empty"):
                runtime.word_audio.create_preview(_state(), " ", context=runtime.word_audio.edit_context)

            audio_facade.synthesize_raw.return_value = ("", None)
            with self.assertRaisesRegex(WordAudioUnavailableError, "no output"):
                runtime.word_audio.create_preview(_state(), "pin", context=runtime.word_audio.edit_context)

            audio_facade.synthesize_raw.return_value = (
                "[sound:outside.mp3]",
                outside_path,
            )
            with self.assertRaisesRegex(WordAudioUnavailableError, "outside"):
                runtime.word_audio.create_preview(_state(), "pin", context=runtime.word_audio.edit_context)

            preview_path = media_dir / "preview.mp3"
            preview_path.write_bytes(b"preview")
            preview = _word_preview(preview_path)
            runtime.word_audio.discard_preview(
                preview,
                protected_paths=(preview_path,),
            )
            self.assertTrue(preview_path.exists())
            runtime.word_audio.discard_preview(preview)
            self.assertTrue(preview_path.exists())  # Cache paths are not preview-owned.
            runtime.word_audio.discard_preview(_word_preview(outside_path))
            self.assertTrue(outside_path.exists())
