"""Tests for the collaborating request-scoped editing services."""

from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.content.corpora.indexed_examples import (
    EXAMPLE_SOURCE_GENERAL,
)
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.mutation_results import (
    EditMutationRecoveryRequiredError,
    MutationIdentity,
    PostWriteSyncState,
)
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EXAMPLE_SOURCE_LLM,
)
from anki_builder_app.deck_content.workflows.editing.media import (
    image_field_html,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
    WordAudioPreview,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from tests.helpers.editing_services import (
    _editing_services,
    _example_candidate,
    _state,
)


class EditingServiceTests(unittest.TestCase):
    """Verify narrow editing services without Discord views or a live Anki client."""

    def test_rejects_state_from_another_template(self) -> None:
        runtime = _editing_services()
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={},
            revision="revision-1",
            template_id="other-template",
        )

        with self.assertRaisesRegex(ValueError, "does not match active template"):
            runtime.query.card_template_for_state(state)

    def test_update_fields_preserves_session_state_when_revision_is_stale(self) -> None:
        repository = Mock()
        repository.ensure_note_revision.side_effect = AnkiConflictError(
            "stale note"
        )
        runtime = _editing_services(repository=repository)
        state = _state()
        original_fields = dict(state.fields)

        with self.assertRaisesRegex(AnkiConflictError, "stale note"):
            runtime.mutations.update_fields(
                state,
                {"Definition": "stale write"},
                mutation_identity=MutationIdentity("stale-update"),
            )

        self.assertEqual(state.revision, "revision-1")
        self.assertEqual(state.fields, original_fields)
        repository.update_note_fields_after_revision_check.assert_not_called()
        repository.sync_full.assert_called_once_with()

    def test_update_image_field_escapes_filename_stores_media_and_syncs(self) -> None:
        repository = Mock()
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        runtime = _editing_services(repository=repository)
        state = _state()

        result = runtime.mutations.update_image_field(
            state,
            "ImageFront",
            'word "front".png',
            b"image-data",
            mutation_identity=MutationIdentity("image-update"),
        )
        field_html = result.fields["ImageFront"]

        self.assertEqual(field_html, '<img src="word &quot;front&quot;.png">')
        repository.store_media_data.assert_called_once_with(
            'word "front".png',
            base64.b64encode(b"image-data").decode("ascii"),
        )
        repository.update_note_fields_after_revision_check.assert_called_once_with(
            42,
            {"ImageFront": field_html},
            expected_revision="revision-1",
        )
        self.assertEqual(state.revision, "revision-2")
        self.assertEqual(repository.sync_full.call_count, 2)

    def test_lookup_definition_uses_template_values_and_language_lookup_terms(self) -> None:
        template = Mock()
        template.template_id = "template"
        template.note_key_field = "NoteKey"
        template.parse_existing_fields.return_value = SimpleNamespace(
            primary="務實",
            secondary="务实",
            part_of_speech="Adjective",
            pronunciation="wu4 shi2",
        )
        language_pack = Mock()
        language_pack.example_lookup_terms.return_value = ["務實", "务实"]
        definition_provider = Mock()
        expected = object()
        definition_provider.lookup.return_value = expected
        runtime = _editing_services(
            card_template=template,
            language_pack=language_pack,
            definition_lookup_provider=definition_provider,
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={},
            revision="revision-1",
            template_id="template",
            display_label="fallback",
        )

        result = runtime.definitions.lookup(state)

        self.assertIs(result, expected)
        language_pack.example_lookup_terms.assert_called_once_with("務實", "务实", "務實")
        definition_provider.lookup.assert_called_once_with(
            term="務實",
            primary="務實",
            secondary="务实",
            part_of_speech="Adjective",
            lookup_terms=("務實", "务实"),
        )

    def test_save_definition_update_persists_and_updates_edit_state(self) -> None:
        repository = Mock()
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        runtime = _editing_services(
            repository=repository,
            card_template=ChineseVocabTemplate(),
        )
        state = _state()

        result = runtime.definitions.save(
            state,
            DefinitionOverride(
                "1. first sense\n2. second sense",
                source="manual",
            ),
            mutation_identity=MutationIdentity("definition-update"),
        )
        fields = result.fields

        self.assertEqual(
            fields,
            {
                "Definition": "1. first sense<br>2. second sense",
                "DefinitionSource": "manual",
                "DefinitionFlag": "",
            },
        )
        repository.update_note_fields_after_revision_check.assert_called_once_with(
            42,
            fields,
            expected_revision="revision-1",
        )
        self.assertEqual(repository.sync_full.call_count, 2)
        self.assertEqual(state.fields["Definition"], fields["Definition"])

    def test_example_picker_fetches_missing_sources_and_reuses_derivable_cache(self) -> None:
        general = _example_candidate("general", EXAMPLE_SOURCE_GENERAL)
        generated = _example_candidate("generated", EXAMPLE_SOURCE_LLM)
        example_provider = Mock()
        example_provider.fetch.side_effect = ((general,), (generated,))
        language_pack = Mock()
        language_pack.example_lookup_terms.return_value = ["term", "secondary"]
        sense_fallback_provider = Mock()
        runtime = _editing_services(
            card_template=ChineseVocabTemplate(),
            language_pack=language_pack,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
        )
        state = _state()

        picker = runtime.examples.create_picker(state)
        cached = runtime.examples.load_picker_source(
            state,
            picker,
            EXAMPLE_SOURCE_GENERAL,
        )
        fetched = runtime.examples.load_picker_source(
            state,
            cached.picker,
            EXAMPLE_SOURCE_LLM,
        )

        self.assertEqual(picker.candidates, (general,))
        self.assertTrue(cached.cache_hit)
        self.assertEqual(cached.picker.candidates, (general,))
        self.assertFalse(fetched.cache_hit)
        self.assertEqual(fetched.picker.candidates, (generated,))
        self.assertEqual(example_provider.fetch.call_count, 2)
        first_call = example_provider.fetch.call_args_list[0].kwargs
        self.assertEqual(first_call["source_filter"], EXAMPLE_SOURCE_ALL)
        self.assertEqual(first_call["primary"], "term")
        self.assertEqual(first_call["secondary"], "term")
        self.assertEqual(first_call["part_of_speech"], "Verb")
        self.assertEqual(first_call["pronunciation"], "pin")
        self.assertEqual(first_call["definition"], "definition")
        self.assertEqual(first_call["definition_source"], "dictionary")
        self.assertEqual(first_call["example_terms"], ["term", "secondary"])
        self.assertIs(first_call["language_pack"], language_pack)
        self.assertIs(
            first_call["sense_fallback_provider"],
            sense_fallback_provider,
        )
        self.assertEqual(
            example_provider.fetch.call_args_list[1].kwargs["source_filter"],
            EXAMPLE_SOURCE_LLM,
        )

    def test_create_rebuild_preview_captures_original_media_and_rejects_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentence_dir = media_dir / "sentences"
            sentence_dir.mkdir(parents=True)
            word_path = media_dir / "word.mp3"
            sentence_path = sentence_dir / "sentence.mp3"
            outside_path = Path(temp_dir) / "outside.mp3"
            for path in (word_path, sentence_path, outside_path):
                path.write_bytes(b"audio")
            runtime = _editing_services(
                card_template=ChineseVocabTemplate(),
                media_dir=media_dir,
            )
            state = _state()
            alt_patch = AltFormPatch("variant", ("canonical",))

            with patch(
                "anki_builder_app.deck_content.workflows.editing.rebuild.rebuild_note_fields",
                return_value=(
                    {"Traditional": "rebuilt"},
                    word_path,
                    sentence_path,
                    (alt_patch,),
                ),
            ):
                preview = runtime.rebuild.create_preview(state)

            self.assertEqual(preview.fields, {"Traditional": "rebuilt"})
            self.assertEqual(preview.word_audio_path, word_path)
            self.assertEqual(preview.sentence_audio_path, sentence_path)
            self.assertEqual(preview.original_word_audio_field, "[sound:old-word.mp3]")
            self.assertEqual(
                preview.original_sentence_audio_field,
                "[sound:old.mp3]",
            )
            self.assertEqual(preview.alt_form_patches, (alt_patch,))

            unsafe_word = media_dir / "unsafe-word.mp3"
            unsafe_word.write_bytes(b"audio")
            with patch(
                "anki_builder_app.deck_content.workflows.editing.rebuild.rebuild_note_fields",
                return_value=({}, unsafe_word, outside_path, ()),
            ), self.assertRaisesRegex(ValueError, "outside its media directory"):
                runtime.rebuild.create_preview(state)
            self.assertFalse(unsafe_word.exists())
            self.assertTrue(outside_path.exists())

            missing_path = media_dir / "missing.mp3"
            with patch(
                "anki_builder_app.deck_content.workflows.editing.rebuild.rebuild_note_fields",
                return_value=({}, missing_path, None, ()),
            ), self.assertRaisesRegex(ValueError, "file is unavailable"):
                runtime.rebuild.create_preview(state)

    def test_save_rebuild_preview_preserves_definition_patches_alt_forms_and_cleans_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentence_dir = media_dir / "sentences"
            sentence_dir.mkdir(parents=True)
            old_word = media_dir / "old-word.mp3"
            old_sentence = sentence_dir / "old.mp3"
            new_word = media_dir / "new-word.mp3"
            new_sentence = sentence_dir / "new-sentence.mp3"
            for path in (old_word, old_sentence, new_word, new_sentence):
                path.write_bytes(b"audio")
            repository = Mock()
            repository.profile.profile_id = "profile"
            repository.find_note_ids_by_model_field.side_effect = (
                lambda field_name, _term: [22] if field_name == "Traditional" else []
            )
            repository.notes_info.return_value = [
                {
                    "noteId": 22,
                    "fields": {
                        "NoteKey": {"value": "canonical-key"},
                        "Traditional": {"value": "canonical"},
                        "Simplified": {"value": "canonical"},
                        "AltForms": {"value": "existing"},
                    },
                }
            ]
            language_pack = Mock()
            language_pack.lookup_terms.side_effect = lambda term: [term]
            runtime = _editing_services(
                repository=repository,
                card_template=ChineseVocabTemplate(),
                language_pack=language_pack,
                media_dir=media_dir,
            )
            state = _state()
            preview = RebuildPreview(
                field_updates=(
                    ("Traditional", "rebuilt"),
                    ("Definition", "new definition"),
                    ("DefinitionSource", "missing"),
                    ("DefinitionFlag", ""),
                    ("Audio", "[sound:new-word.mp3]"),
                    ("SentenceAudio", "[sound:new-sentence.mp3]"),
                ),
                word_audio_path=new_word,
                sentence_audio_path=new_sentence,
                original_word_audio_field="[sound:old-word.mp3]",
                original_sentence_audio_field="[sound:old.mp3]",
                alt_form_patches=(AltFormPatch("variant", ("canonical",)),),
            )

            result = runtime.rebuild.save_preview(
                state,
                preview,
                preserve_definition=True,
                mutation_identity=MutationIdentity("rebuild-update"),
            )
            fields = result.fields

            self.assertEqual(fields["Definition"], "definition")
            self.assertEqual(fields["DefinitionSource"], "dictionary")
            self.assertEqual(state.fields["Traditional"], "rebuilt")
            self.assertFalse(old_word.exists())
            self.assertFalse(old_sentence.exists())
            self.assertTrue(new_word.exists())
            self.assertTrue(new_sentence.exists())
            self.assertEqual(repository.store_media_path.call_count, 2)
            self.assertEqual(
                repository.update_note_fields_after_revision_check.call_count,
                2,
            )
            canonical_fields = (
                repository.update_note_fields_after_revision_check.call_args_list[1].args[1]
            )
            self.assertIn("variant", canonical_fields["AltForms"])
            repository.add_tags_after_revision_check.assert_called_once()
            self.assertEqual(
                repository.add_tags_after_revision_check.call_args.args,
                (22, ["has-alt-forms"]),
            )
            self.assertEqual(repository.sync_full.call_count, 2)

    def test_rebuild_tag_failure_blocks_once_without_uploading_partial_fields(
        self,
    ) -> None:
        repository = Mock()
        repository.profile.profile_id = "profile"
        repository.find_note_ids_by_model_field.side_effect = (
            lambda field_name, _term: [22] if field_name == "Traditional" else []
        )
        repository.notes_info.return_value = [
            {
                "noteId": 22,
                "fields": {
                    "NoteKey": {"value": "canonical-key"},
                    "Traditional": {"value": "canonical"},
                    "Simplified": {"value": "canonical"},
                    "AltForms": {"value": ""},
                },
            }
        ]
        repository.update_note_fields_after_revision_check.side_effect = (
            "revision-main",
            "revision-alt-form",
        )
        repository.add_tags_after_revision_check.side_effect = ConnectionResetError(
            "private tag transport detail"
        )
        language_pack = Mock()
        language_pack.lookup_terms.side_effect = lambda term: [term]
        runtime = _editing_services(
            repository=repository,
            card_template=ChineseVocabTemplate(),
            language_pack=language_pack,
        )
        preview = RebuildPreview(
            field_updates=(("Traditional", "rebuilt"),),
            word_audio_path=None,
            sentence_audio_path=None,
            original_word_audio_field="",
            original_sentence_audio_field="",
            alt_form_patches=(AltFormPatch("variant", ("canonical",)),),
        )

        with self.assertRaises(EditMutationRecoveryRequiredError) as raised:
            runtime.rebuild.save_preview(
                _state(),
                preview,
                mutation_identity=MutationIdentity("rebuild-tag-partial"),
            )

        coordinator = runtime.mutations.sync_coordinator
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertEqual(repository.sync_full.call_count, 1)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )
        self.assertIn("Do not retry", str(raised.exception))
        self.assertNotIn("private tag transport detail", str(raised.exception))

    def test_rebuild_preview_cleanup_is_path_safe_and_honors_protected_media(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            sentence_dir = media_dir / "sentences"
            sentence_dir.mkdir(parents=True)
            word_path = media_dir / "word.mp3"
            sentence_path = sentence_dir / "sentence.mp3"
            outside_path = Path(temp_dir) / "outside.mp3"
            for path in (word_path, sentence_path, outside_path):
                path.write_bytes(b"audio")
            runtime = _editing_services(
                card_template=ChineseVocabTemplate(),
                media_dir=media_dir,
            )
            preview = RebuildPreview(
                field_updates=(),
                word_audio_path=word_path,
                sentence_audio_path=sentence_path,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )

            runtime.rebuild.discard_preview(
                preview,
                protected_paths=(word_path,),
            )
            runtime.rebuild.discard_preview(
                RebuildPreview(
                    field_updates=(),
                    word_audio_path=outside_path,
                    sentence_audio_path=None,
                    original_word_audio_field="",
                    original_sentence_audio_field="",
                    alt_form_patches=(),
                )
            )

            self.assertTrue(word_path.exists())
            self.assertFalse(sentence_path.exists())
            self.assertTrue(outside_path.exists())

    def test_image_field_html_escapes_filename(self) -> None:
        self.assertEqual(
            image_field_html('word "front".png'),
            '<img src="word &quot;front&quot;.png">',
        )

    def test_word_audio_preview_requires_input_tts_and_audio_field(self) -> None:
        values = {
            "pronunciation_input": "pin1",
            "display_pronunciation": "pin",
            "tts_input": "tts:pin1",
            "anki_field_updates": (),
            "audio_field": "[sound:word.mp3]",
            "audio_path": Path("word.mp3"),
            "original_audio_field": "",
        }

        for field_name in ("pronunciation_input", "tts_input", "audio_field"):
            with self.subTest(field_name=field_name):
                with self.assertRaises(ValueError):
                    WordAudioPreview(**{**values, field_name: " "})

    def test_sentence_preview_requires_text_html_and_audio_field(self) -> None:
        values = {
            "sentence_text": "sentence",
            "pronunciation_text": "sentence",
            "example_html": "<b>sentence</b>",
            "example_source": "custom",
            "example_flag": "",
            "audio_field": "[sound:sentence.mp3]",
            "audio_path": Path("sentence.mp3"),
            "original_audio_field": "",
        }

        for field_name in ("sentence_text", "example_html", "audio_field"):
            with self.subTest(field_name=field_name):
                with self.assertRaises(ValueError):
                    SentenceAudioPreview(**{**values, field_name: " "})




if __name__ == "__main__":
    unittest.main()
