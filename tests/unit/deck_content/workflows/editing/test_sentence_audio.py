"""Edge spoken-sentence edits preserve the complete example draft."""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, CHINESE_VOICES
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.editing.media import (
    delete_audio_file,
    parse_sound_filename,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    InvalidSentencePronunciationError,
    SentenceAudioPreview,
    SentenceAudioUnavailableError,
)
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.tts.edge_tts import EdgeTtsError
from tests.helpers.audio_editing import audio_editor
from tests.helpers.editing_services import (
    _editing_services,
    _sentence_language_pack,
    _state,
)


class SpokenSentenceAudioTests(unittest.TestCase):
    def test_only_explicit_pronunciation_edits_mark_a_preview_manual(self):
        for preset in (CHINESE_VOICES[0], CHINESE_INDEX_VOICE):
            with self.subTest(voice=preset.preset_id), TemporaryDirectory() as directory:
                editor = audio_editor(directory, preset)
                editor.index.cache_identity.return_value = "indextts-provenance-v1-" + "a" * 64

                def write_audio(text, path, **kwargs):
                    path.write_bytes(b"index-audio")
                    return True

                editor.index.synthesize_to_mp3.side_effect = write_audio
                persistence = Mock()
                sentence = replace(editor.sentence, mutations=persistence)
                original = sentence.create_preview(editor.state, "這一行很長。", example_source="corpus")
                self.assertFalse(original.custom_audio)
                sentence.save_preview(editor.state, original, mutation_identity=MutationIdentity("normal"))
                self.assertEqual(persistence.update_fields.call_args.kwargs["audio_origin"], "generated")
                custom = sentence.replace_pronunciation(original, "這一行很長。", context=sentence.edit_context)
                self.assertTrue(custom.custom_audio)
                sentence.save_preview(editor.state, custom, mutation_identity=MutationIdentity("manual"))
                self.assertEqual(persistence.update_fields.call_args.kwargs["audio_origin"], "manual")
                changed_text = sentence.replace_text(editor.state, custom, "這是另一行。")
                self.assertFalse(changed_text.custom_audio)
                sentence.save_preview(editor.state, changed_text, mutation_identity=MutationIdentity("new-normal"))
                self.assertEqual(persistence.update_fields.call_args.kwargs["audio_origin"], "generated")

    def test_identical_replacements_are_independent_and_preserve_cached_audio(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            original = editor.sentence.create_preview(editor.state, "這一行很長。", example_source="corpus")
            first = editor.sentence.replace_pronunciation(original, "這一航很長。", context=editor.sentence.edit_context)
            second = editor.sentence.replace_pronunciation(original, "這一航很長。", context=editor.sentence.edit_context)
            self.assertNotEqual(first.audio_path, second.audio_path)
            self.assertEqual(first.audio_field, second.audio_field)
            editor.sentence.discard_preview(second)
            editor.sentence.save_preview(editor.state, first, mutation_identity=MutationIdentity("survivor"))
            editor.repository.store_media_path.assert_called_once_with(first.audio_path)
            self.assertFalse(first.audio_path.parent.exists())
            self.assertTrue(original.audio_path.exists())
            third = editor.sentence.replace_pronunciation(original, "這一航很長。", context=editor.sentence.edit_context)
            self.assertEqual(editor.edge.synthesize_to_mp3.call_count, 2)
            editor.sentence.discard_preview(original)
            editor.sentence.discard_preview(third)

    def test_non_preview_custom_edits_cannot_bypass_boundary(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            with self.assertRaisesRegex(ValueError, "spoken-text preview"):
                editor.sentence.regenerate(editor.state, "這一HANG2", mutation_identity=MutationIdentity("no-write"))
            self.assertEqual(editor.edge.mock_calls + editor.index.mock_calls + editor.repository.mock_calls, [])

    def test_each_voice_preserves_example_and_metadata_when_saving(self):
        for preset in CHINESE_VOICES[:3]:
            with self.subTest(voice=preset.preset_id), TemporaryDirectory() as directory:
                editor = audio_editor(directory, preset)
                original = editor.sentence.create_preview(
                    editor.state, "這一行很長。", example_source="corpus", example_flag="unpc",
                    example_translation="This line is long.",
                )
                updated = editor.sentence.replace_pronunciation(
                    original, "這一航很長。", context=editor.sentence.edit_context,
                )
                self.assertEqual(updated, replace(
                    original, pronunciation_text="這一航很長。", audio_field=updated.audio_field,
                    audio_path=updated.audio_path, custom_audio=True,
                ))
                self.assertEqual(updated.audio_path.read_text(), f"{preset.settings.voice}:這一航很長。")
                self.assertEqual(editor.edge.synthesize_to_mp3.call_args.kwargs["pad_seconds"], 0)
                self.assertEqual(editor.repository.mock_calls, [])
                result = editor.sentence.save_preview(editor.state, updated, mutation_identity=MutationIdentity("save"))
                self.assertEqual(result.fields[editor.sentence.query.card_template.example_field], original.example_html)
                self.assertEqual(result.fields["ExampleSource"], "corpus")
                self.assertEqual(result.fields["ExampleFlag"], "unpc")
                self.assertEqual(editor.state.fields["ExampleTranslation"], original.example_translation)
                self.assertEqual(editor.state.fields["Pinyin"], "háng")
                self.assertEqual(editor.edge.synthesize_to_mp3.call_count, 2)
                self.assertEqual(editor.index.mock_calls, [])

    def test_failure_and_stale_voice_leave_original_preview_and_card_intact(self):
        with TemporaryDirectory() as directory:
            editor = audio_editor(directory, CHINESE_VOICES[0])
            original = editor.sentence.create_preview(editor.state, "這一行很長。", example_source="corpus")
            before = dict(editor.state.fields)
            changed = audio_editor(directory, CHINESE_VOICES[1])
            with self.assertRaisesRegex(ValueError, "voice changed"):
                changed.sentence.replace_pronunciation(original, "航", context=editor.sentence.edit_context)
            with self.assertRaises(ValueError):
                editor.sentence.replace_pronunciation(original, "HANG2", context=editor.sentence.edit_context)
            editor.edge.synthesize_to_mp3.side_effect = EdgeTtsError(
                provider_id="edge_tts", operation="synthesize", message="offline",
                kind=ExternalCallFailureKind.UNAVAILABLE, retryable=True,
            )
            with self.assertLogs(level="WARNING"), self.assertRaises(SentenceAudioUnavailableError):
                editor.sentence.replace_pronunciation(original, "這一航很長。", context=editor.sentence.edit_context)
            self.assertTrue(original.audio_path.exists())
            self.assertEqual(editor.state.fields, before)
            self.assertEqual(editor.repository.mock_calls + editor.index.mock_calls, [])


class SentenceAudioLifecycleTests(unittest.TestCase):
    def test_sentence_preview_creation_and_resynthesis_are_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentences = media_dir / "sentences"
            sentences.mkdir(parents=True)
            first_path = sentences / "first.mp3"
            second_path = sentences / "second.mp3"
            third_path = sentences / "third.mp3"
            for path in (first_path, second_path, third_path):
                path.write_bytes(b"audio")
            language_pack = Mock()
            language_pack.format_example_html.side_effect = (
                lambda text, primary, secondary: f"<{primary}/{secondary}>{text}"
            )
            language_pack.generated_sentence_audio_input.side_effect = (
                lambda **kwargs: SimpleNamespace(
                    sentence_text=f"tts:{kwargs['example_html']}",
                    term_text=kwargs["primary"],
                    pronunciation_hint=kwargs["pronunciation"],
                )
            )
            language_pack.prepare_sentence_audio_input.side_effect = (
                lambda value: "" if value == "invalid" else f"raw:{value}"
            )
            audio_facade = Mock()
            audio_facade.synthesize_sentence.side_effect = (
                ("[sound:first.mp3]", first_path),
                ("[sound:second.mp3]", second_path),
            )
            audio_facade.synthesize_raw.return_value = (
                "[sound:third.mp3]",
                third_path,
            )
            runtime = _editing_services(
                card_template=ChineseVocabTemplate(),
                language_pack=language_pack,
                audio_facade=audio_facade,
                media_dir=media_dir,
            )
            state = _state()

            original = runtime.sentence_audio.create_preview(
                state,
                " first sentence ",
                example_source="corpus",
                example_flag="GEN",
            )
            edited = runtime.sentence_audio.replace_text(
                state,
                original,
                "second sentence",
            )
            pronounced = runtime.sentence_audio.replace_pronunciation(
                edited,
                " pin1 ",
                context=runtime.sentence_audio.edit_context,
            )

            self.assertEqual(original.sentence_text, "first sentence")
            self.assertEqual(edited.sentence_text, "second sentence")
            self.assertNotEqual(edited.audio_path, second_path)
            self.assertEqual(edited.audio_path.read_bytes(), second_path.read_bytes())
            self.assertEqual(pronounced.pronunciation_text, "pin1")
            self.assertNotEqual(pronounced.audio_path, third_path)
            self.assertEqual(pronounced.audio_path.read_bytes(), third_path.read_bytes())
            self.assertEqual(pronounced.example_source, "corpus")
            self.assertEqual(pronounced.original_audio_field, "[sound:old.mp3]")

            with self.assertRaisesRegex(
                InvalidSentencePronunciationError,
                "Pronunciation input",
            ):
                runtime.sentence_audio.replace_pronunciation(edited, "invalid", context=runtime.sentence_audio.edit_context)
            with self.assertRaisesRegex(ValueError, "example cannot be empty"):
                runtime.sentence_audio.create_preview(
                    state,
                    " ",
                    example_source="custom",
                )
            with self.assertRaisesRegex(ValueError, "example cannot be empty"):
                runtime.sentence_audio.replace_text(state, edited, " ")

    def test_sentence_preview_requires_output_and_save_replaces_old_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentences = media_dir / "sentences"
            sentences.mkdir(parents=True)
            old_path = sentences / "old.mp3"
            new_path = sentences / "new.mp3"
            old_path.write_bytes(b"old")
            new_path.write_bytes(b"new")
            repository = Mock()
            audio_facade = Mock()
            audio_facade.synthesize_sentence.return_value = (
                "[sound:missing.mp3]",
                None,
            )
            runtime = _editing_services(
                repository=repository,
                card_template=ChineseVocabTemplate(),
                language_pack=_sentence_language_pack(),
                audio_facade=audio_facade,
                media_dir=media_dir,
            )
            state = _state()

            with self.assertRaisesRegex(
                SentenceAudioUnavailableError,
                "no output",
            ):
                runtime.sentence_audio.create_preview(
                    state,
                    "sentence",
                    example_source="custom",
                )

            outside_path = Path(temp_dir) / "outside.mp3"
            outside_path.write_bytes(b"outside")
            audio_facade.synthesize_sentence.return_value = (
                "[sound:outside.mp3]",
                outside_path,
            )
            with self.assertRaisesRegex(
                SentenceAudioUnavailableError,
                "outside the sentence media directory",
            ):
                runtime.sentence_audio.create_preview(
                    state,
                    "sentence",
                    example_source="custom",
                )

            preview = SentenceAudioPreview(
                sentence_text="sentence",
                pronunciation_text="sentence",
                example_html="<b>sentence</b>",
                example_source="custom",
                example_flag="review",
                audio_field="[sound:new.mp3]",
                audio_path=new_path,
                original_audio_field="[sound:old.mp3]",
            )
            result = runtime.sentence_audio.save_preview(
                state,
                preview,
                mutation_identity=MutationIdentity("sentence-audio-update"),
            )
            updates = result.fields

            self.assertEqual(updates["ExampleFrag"], "<b>sentence</b>")
            self.assertEqual(updates["SentenceAudio"], "[sound:new.mp3]")
            self.assertEqual(state.fields["ExampleFlag"], "review")
            self.assertTrue(old_path.exists())
            self.assertTrue(new_path.exists())
            repository.store_media_path.assert_called_once_with(new_path)
            repository.update_note_fields_after_revision_check.assert_called_once_with(
                state.note_id,
                updates,
                expected_revision="revision-1",
            )
            self.assertEqual(repository.sync_full.call_count, 2)

    def test_sentence_preview_discard_and_audio_deletion_are_path_safe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentence_dir = media_dir / "sentences"
            sentence_dir.mkdir(parents=True)
            preview_path = sentence_dir / "preview.mp3"
            preview_path.write_bytes(b"preview")
            preview = SentenceAudioPreview(
                sentence_text="sentence",
                pronunciation_text="sentence",
                example_html="sentence",
                example_source="custom",
                example_flag="",
                audio_field="[sound:preview.mp3]",
                audio_path=preview_path,
                original_audio_field="",
            )
            runtime = _editing_services(media_dir=media_dir)

            runtime.sentence_audio.discard_preview(
                preview,
                protected_paths=(preview_path,),
            )
            self.assertTrue(preview_path.exists())
            runtime.sentence_audio.discard_preview(preview)
            self.assertTrue(preview_path.exists())  # Cache paths are not preview-owned.

            outside = Path(temp_dir) / "outside.mp3"
            outside.write_bytes(b"outside")
            outside_preview = SentenceAudioPreview(
                sentence_text="sentence",
                pronunciation_text="sentence",
                example_html="sentence",
                example_source="custom",
                example_flag="",
                audio_field="[sound:outside.mp3]",
                audio_path=outside,
                original_audio_field="",
            )
            runtime.sentence_audio.discard_preview(outside_preview)
            delete_audio_file("[sound:../outside.mp3]", [media_dir])
            self.assertTrue(outside.exists())
            self.assertEqual(parse_sound_filename("[sound:file.mp3]"), "file.mp3")
            self.assertIsNone(parse_sound_filename("prefix [sound:file.mp3]"))
