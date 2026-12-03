"""Tests for template-neutral note rebuild policy."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock

from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
)
from anki_builder_app.deck_content.workflows.rebuild import (
    RebuildPreview,
    ensure_rebuild_supported,
    normalize_example_html,
    preserve_definition_fields,
    render_rebuilt_fields,
    should_preserve_existing_definition,
    should_preserve_existing_llm_definition,
    rebuild_note_fields,
    RebuildRuntime,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.dictionary_card_families import DictionaryFamilyConflictError
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows


def _kaikki_rebuild_runtime():
    runtime = Mock(spec=RebuildRuntime)
    template = ChineseVocabTemplate()
    runtime.language_pack = chinese_language_pack_with_entries(zhou_rows())
    runtime.media_dir = Path("unused-offline-media")
    runtime.card_template_for_state.return_value = template
    runtime.find_notes_by_lookup_term.return_value = []
    runtime.synthesize_word_audio.return_value = ("", None)
    runtime.synthesize_sentence_audio.return_value = ("", None)
    return runtime, template


class RebuildPolicyTests(unittest.TestCase):
    def test_scoped_split_rebuild_preserves_saved_reading_in_fields_and_both_audio_inputs(self) -> None:
        for reading in ("zhōu", "yù"):
            with self.subTest(reading=reading):
                runtime, template = _kaikki_rebuild_runtime()
                key = f"粥␟␟character␟{reading}␟k2␟s1"
                state = NoteEditState(
                    note_id=100, note_key=key, template_id=template.template_id, revision="offline",
                    fields={"NoteKey": key, "Traditional": "粥", "POS": "Character",
                            "Pinyin": reading, "Definition": "reviewed sell", "DefinitionSource": "wiktionary",
                            "ExampleFrag": "我喝粥。"},
                )

                fields, *_ = rebuild_note_fields(state, runtime)

                self.assertEqual(fields["NoteKey"], key)
                self.assertEqual(fields["Pinyin"], reading)
                self.assertEqual(fields["Definition"], state.fields["Definition"])
                runtime.synthesize_word_audio.assert_called_once_with(
                    term="粥", pronunciation=reading, output_dir="unused-offline-media", force_refresh=True,
                )
                runtime.synthesize_sentence_audio.assert_called_once_with(
                    sentence="我喝粥。", term="粥", pronunciation=reading,
                    output_dir="unused-offline-media/sentences", force_refresh=True,
                )

    def test_scoped_split_rebuild_requires_review_for_an_unsupported_saved_reading_before_audio(self) -> None:
        runtime, template = _kaikki_rebuild_runtime()
        key = "粥␟␟character␟mā␟k2␟s1"
        state = NoteEditState(
            note_id=100, note_key=key, template_id=template.template_id, revision="offline",
            fields={"NoteKey": key, "Traditional": "粥", "POS": "Character", "Pinyin": "mā",
                    "Definition": "reviewed sell", "DefinitionSource": "wiktionary"},
        )

        with self.assertRaises(DictionaryFamilyConflictError):
            rebuild_note_fields(state, runtime)

        runtime.synthesize_word_audio.assert_not_called()
        runtime.synthesize_sentence_audio.assert_not_called()

    def test_scoped_rebuild_uses_its_etymology_and_legacy_ambiguity_requires_selection(self) -> None:
        runtime, template = _kaikki_rebuild_runtime()
        for suffix in ("␟k2", "␟k2␟s1", ""):
            with self.subTest(suffix=suffix):
                key = "粥␟␟character␟zhōu" + suffix
                state = NoteEditState(
                    note_id=100, note_key=key, template_id=template.template_id, revision="offline",
                    fields={"NoteKey": key, "Traditional": "粥", "Simplified": "", "POS": "Character",
                            "Pinyin": "zhōu", "Definition": "reviewed sell", "DefinitionSource": "wiktionary"},
                )
                if not suffix:
                    runtime.synthesize_word_audio.reset_mock()
                    with self.assertRaises(DictionaryFamilyConflictError):
                        rebuild_note_fields(state, runtime)
                    runtime.synthesize_word_audio.assert_not_called()
                    continue
                fields, *_ = rebuild_note_fields(state, runtime)
                self.assertNotIn("congee", fields["Definition"])
                self.assertIn("sell", fields["Definition"])
                self.assertEqual(fields["NoteKey"], key if "s1" in suffix else "粥␟␟character␟yù␟k2")

    def test_rebuild_preview_owns_immutable_field_and_media_snapshots(self) -> None:
        patch = AltFormPatch("variant", ("canonical",))
        preview = RebuildPreview(
            field_updates=(("Definition", "new"),),
            word_audio_path=Path("word.mp3"),
            sentence_audio_path=None,
            original_word_audio_field="[sound:old.mp3]",
            original_sentence_audio_field="",
            alt_form_patches=(patch,),
        )

        fields = preview.fields
        fields["Definition"] = "mutated"

        self.assertEqual(preview.fields, {"Definition": "new"})
        self.assertEqual(preview.media_paths, (Path("word.mp3"),))
        self.assertEqual(preview.alt_form_patches, (patch,))

    def test_rebuild_preview_rejects_invalid_field_snapshots(self) -> None:
        values = {
            "word_audio_path": None,
            "sentence_audio_path": None,
            "original_word_audio_field": "",
            "original_sentence_audio_field": "",
            "alt_form_patches": (),
        }
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            RebuildPreview(field_updates=(("", "value"),), **values)
        with self.assertRaisesRegex(ValueError, "must be unique"):
            RebuildPreview(
                field_updates=(("Definition", "one"), ("Definition", "two")),
                **values,
            )

    def test_rebuild_capability_is_explicit(self) -> None:
        unsupported = CardTemplate(
            template_id="unsupported",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
        )
        with self.assertRaisesRegex(ValueError, "does not support rebuild"):
            ensure_rebuild_supported(unsupported)

    def test_definition_preservation_keeps_reviewed_or_llm_fallbacks(self) -> None:
        template = ChineseVocabTemplate()
        reviewed = {
            "Definition": "reviewed definition",
            "DefinitionSource": "custom",
            "DefinitionFlag": "Reviewed",
        }
        llm = {
            "Definition": "generated definition",
            "DefinitionSource": "missing",
            "DefinitionFlag": "LLM generated",
        }

        self.assertTrue(should_preserve_existing_definition(reviewed, "cedict", template))
        self.assertTrue(should_preserve_existing_llm_definition(llm, "missing", template))
        self.assertFalse(should_preserve_existing_definition(reviewed, "wiktionary", template))

    def test_preserve_definition_fields_copies_only_template_metadata(self) -> None:
        template = ChineseVocabTemplate()
        result = preserve_definition_fields(
            {"Definition": "new", "ExampleFrag": "new example"},
            {
                "Definition": "old",
                "DefinitionSource": "custom",
                "DefinitionFlag": "Reviewed",
                "ExampleFrag": "old example",
            },
            template,
        )

        self.assertEqual(result["Definition"], "old")
        self.assertEqual(result["DefinitionSource"], "custom")
        self.assertEqual(result["DefinitionFlag"], "Reviewed")
        self.assertEqual(result["ExampleFrag"], "new example")

    def test_normalize_example_html_repairs_markup_and_highlights_longest_term(self) -> None:
        result = normalize_example_html(
            "&lt;b&gt;long term&lt;/b&gt; example",
            ["term", "long term"],
        )

        self.assertEqual(
            result,
            '<b><span style="color: #e8a0a0;">long term</span></b> example',
        )

    def test_render_rebuilt_fields_uses_template_and_definition_override(self) -> None:
        template = ChineseVocabTemplate()
        language_pack = Mock()
        language_pack.character_breakdown.return_value = "breakdown"

        fields = render_rebuilt_fields(
            primary="primary",
            secondary="secondary",
            part_of_speech_label="Noun",
            part_of_speech_key="noun",
            pronunciation="reading",
            word_audio_field="[sound:word.mp3]",
            sentence_audio_field="[sound:sentence.mp3]",
            example_html="example",
            example_translation="translation",
            example_source="corpus",
            example_flag="source-flag",
            definitions=(),
            definition_source="custom",
            definition_flag="Reviewed",
            definition_html_override="kept definition",
            image_field="back-image",
            image_front_field="front-image",
            usage_notes="notes",
            alt_forms_field="alias",
            source="source-url",
            language_pack=language_pack,
            template=template,
        )

        self.assertEqual(fields["Definition"], "kept definition")
        self.assertEqual(fields["Traditional"], "primary")
        self.assertEqual(fields["Simplified"], "secondary")
        self.assertEqual(fields["CharBreakdown"], "breakdown")


if __name__ == "__main__":
    unittest.main()
