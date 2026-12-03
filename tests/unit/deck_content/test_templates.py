"""Tests for card template metadata."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.candidate_helpers import ALT_FORMS_SEPARATOR
from anki_builder_app.deck_content.templates import (
    CHINESE_VOCAB_TEMPLATE_ID,
    CardTemplate,
    CardTemplateFieldData,
    CardTemplateRegistry,
    ChineseVocabTemplate,
    EditStateFieldMap,
    TemplateEditAction,
    JapaneseVocabTemplate,
    EDIT_ACTION_REDO_WORD_AUDIO,
    EDIT_ACTION_REBUILD_CARD,
    EDIT_ACTION_NEW_EXAMPLE,
    EDIT_ACTION_EDIT_EXAMPLE,
    EDIT_ACTION_CUSTOM_EXAMPLE,
    EDIT_ACTION_CUSTOM_DEFINITION,
    EDIT_ACTION_LOOKUP_DEFINITION,
    EDIT_ACTION_ADD_IMAGE,
)
from anki_builder_app.deck_content.schema import DEFAULT_REQUIRED_MODEL_FIELDS


class ChineseVocabTemplateTests(unittest.TestCase):
    """Verify the current Chinese Anki model is exposed as a template."""

    def test_template_matches_current_chinese_note_shape(self) -> None:
        template = ChineseVocabTemplate()

        self.assertEqual(template.template_id, CHINESE_VOCAB_TEMPLATE_ID)
        self.assertEqual(template.required_fields, tuple(DEFAULT_REQUIRED_MODEL_FIELDS))
        self.assertEqual(template.note_key_field, "NoteKey")
        self.assertEqual(template.lookup_fields, ("Traditional", "Simplified", "AltForms"))
        self.assertEqual(
            template.edit_state_fields,
            EditStateFieldMap(
                primary="Traditional",
                secondary="Simplified",
                part_of_speech="POS",
                pronunciation="Pinyin",
            ),
        )
        self.assertEqual(template.multi_value_lookup_fields, ("AltForms",))
        self.assertEqual(template.multi_value_separator, ALT_FORMS_SEPARATOR)
        self.assertEqual(template.definition_field, "Definition")
        self.assertEqual(template.definition_flag_field, "DefinitionFlag")
        self.assertEqual(template.definition_source_field, "DefinitionSource")
        self.assertEqual(template.example_field, "ExampleFrag")
        self.assertIsNone(template.example_translation_field)
        self.assertEqual(template.example_flag_field, "ExampleFlag")
        self.assertEqual(template.example_source_field, "ExampleSource")
        self.assertEqual(template.word_audio_field, "Audio")
        self.assertEqual(template.sentence_audio_field, "SentenceAudio")
        self.assertEqual(template.alt_forms_field, "AltForms")
        self.assertEqual(template.image_fields, (("Back", "Image"), ("Front", "ImageFront")))
        self.assertEqual(template.pronunciation_label, "Pinyin")
        self.assertTrue(template.rebuild_enabled)

    def test_chinese_template_declares_supported_edit_actions(self) -> None:
        template = ChineseVocabTemplate()

        self.assertEqual(
            template.edit_action_ids(),
            (
                EDIT_ACTION_REDO_WORD_AUDIO,
                EDIT_ACTION_NEW_EXAMPLE,
                EDIT_ACTION_EDIT_EXAMPLE,
                EDIT_ACTION_CUSTOM_EXAMPLE,
                EDIT_ACTION_CUSTOM_DEFINITION,
                EDIT_ACTION_LOOKUP_DEFINITION,
                EDIT_ACTION_ADD_IMAGE,
                EDIT_ACTION_REBUILD_CARD,
            ),
        )
        self.assertTrue(template.supports_edit_action(EDIT_ACTION_ADD_IMAGE))
        self.assertIn("Audio", template.editable_field_names())
        self.assertIn("Pinyin", template.editable_field_names())
        self.assertIn("ExampleFrag", template.editable_field_names())
        self.assertIn("Definition", template.editable_field_names())
        self.assertIn("DefinitionSource", template.editable_field_names())
        self.assertIn("ImageFront", template.editable_field_names())
        self.assertIn("NoteKey", template.editable_field_names())

    def test_custom_template_edit_actions_expose_supported_fields(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Front", "Back"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(primary="Front"),
            edit_actions=(
                TemplateEditAction("edit.front", "Edit Front", ("Front", "Back", "Front")),
            ),
        )

        self.assertEqual(template.edit_action_ids(), ("edit.front",))
        self.assertEqual(template.editable_field_names(), ("Front", "Back"))
        self.assertTrue(template.supports_edit_action("edit.front"))
        self.assertFalse(template.supports_edit_action(EDIT_ACTION_REBUILD_CARD))

    def test_required_field_validation_belongs_to_the_template_contract(self) -> None:
        template = ChineseVocabTemplate()

        self.assertEqual(template.require_field("Definition", "rebuild"), "Definition")
        with self.assertRaisesRegex(ValueError, "rebuild requires a card template field"):
            template.require_field(None, "rebuild")

    def test_rebuild_action_requires_template_rebuild_opt_in(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Front", "Back"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(primary="Front"),
            edit_actions=(
                TemplateEditAction(EDIT_ACTION_REBUILD_CARD, "Rebuild Card", ("Front",)),
            ),
        )

        self.assertIn(EDIT_ACTION_REBUILD_CARD, template.edit_action_ids())
        self.assertFalse(template.rebuild_enabled)
        self.assertFalse(template.supports_edit_action(EDIT_ACTION_REBUILD_CARD))

    def test_custom_template_defaults_are_not_chinese_fields(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Front", "Back"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(primary="Front"),
        )

        self.assertIsNone(template.definition_field)
        self.assertIsNone(template.example_field)
        self.assertIsNone(template.word_audio_field)
        self.assertIsNone(template.sentence_audio_field)
        self.assertIsNone(template.alt_forms_field)
        self.assertEqual(template.image_fields, ())
        self.assertEqual(template.pronunciation_label, "Pronunciation")
        self.assertFalse(template.rebuild_enabled)

    def test_template_registry_resolves_by_template_id(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Front", "Back"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(primary="Front"),
        )
        registry = CardTemplateRegistry({template.template_id: template})

        self.assertIs(registry.get("custom-template"), template)
        with self.assertRaisesRegex(ValueError, "unknown card template: missing-template"):
            registry.get("missing-template")

    def test_parse_existing_fields_uses_template_field_map(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Expression", "Reading"),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(
                primary="Expression",
                secondary="Reading",
                part_of_speech="PartOfSpeech",
                pronunciation="Pronunciation",
            ),
        )

        parsed = template.parse_existing_fields(
            {
                "Key": "custom-key",
                "Expression": "custom-expression",
                "Reading": "custom-reading",
                "PartOfSpeech": "Adj",
                "Pronunciation": "custom-pronunciation",
            }
        )

        self.assertEqual(parsed.note_key, "custom-key")
        self.assertEqual(parsed.primary, "custom-expression")
        self.assertEqual(parsed.secondary, "custom-reading")
        self.assertEqual(parsed.part_of_speech, "Adj")
        self.assertEqual(parsed.pronunciation, "custom-pronunciation")
        self.assertEqual(parsed.display_label, "custom-expression (custom-reading)")

    def test_candidate_note_key_uses_configured_rendered_field(self) -> None:
        template = CardTemplate(
            template_id="custom-template",
            required_fields=("Key", "Front"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(primary="Front"),
        )

        self.assertEqual(template.candidate_note_key({"Key": "generated-key"}), "generated-key")
        with self.assertRaisesRegex(ValueError, "custom-template did not render Key"):
            template.candidate_note_key({})

    def test_render_candidate_fields_matches_current_chinese_model(self) -> None:
        template = ChineseVocabTemplate()

        fields = template.render_candidate_fields(
            CardTemplateFieldData(
                primary="a&b",
                secondary="<simp>",
                part_of_speech_label="Verb & Noun",
                part_of_speech_key="verb",
                pronunciation="pin <yin>",
                word_audio_field="[sound:word.mp3]",
                sentence_audio_field="[sound:sent.mp3]",
                example_html="<b>example</b>",
                example_translation="ignored for Chinese",
                example_source="corpus & source",
                example_flag="flag<1>",
                definitions=("one <two>", "three & four"),
                definition_source="llm<",
                definition_flag="LLM-generated",
                language_notes_html="<ul><li>a</li></ul>",
                image_field='<img src="back.png">',
                image_front_field='<img src="front.png">',
                notes="<p>notes</p>",
                alt_forms="a|b & c",
                source="http://example.test/?a=1&b=2",
            )
        )

        self.assertEqual(fields["NoteKey"], "a&b\u241f<simp>\u241fverb\u241fpin <yin>")
        self.assertEqual(fields["Traditional"], "a&amp;b")
        self.assertEqual(fields["Simplified"], "&lt;simp&gt;")
        self.assertEqual(fields["POS"], "Verb &amp; Noun")
        self.assertEqual(fields["Pinyin"], "pin &lt;yin&gt;")
        self.assertEqual(fields["Audio"], "[sound:word.mp3]")
        self.assertEqual(fields["SentenceAudio"], "[sound:sent.mp3]")
        self.assertEqual(fields["ExampleFrag"], "<b>example</b>")
        self.assertEqual(fields["ExampleFlag"], "flag&lt;1&gt;")
        self.assertEqual(fields["ExampleSource"], "corpus &amp; source")
        self.assertEqual(fields["Definition"], "1. one &lt;two&gt;<br>2. three &amp; four")
        self.assertEqual(fields["DefinitionFlag"], "LLM-generated")
        self.assertEqual(fields["DefinitionSource"], "llm&lt;")
        self.assertEqual(fields["CharBreakdown"], "<ul><li>a</li></ul>")
        self.assertEqual(fields["Image"], '<img src="back.png">')
        self.assertEqual(fields["ImageFront"], '<img src="front.png">')
        self.assertEqual(fields["Notes"], "<p>notes</p>")
        self.assertEqual(fields["AltForms"], "a|b &amp; c")
        self.assertEqual(fields["Source"], "http://example.test/?a=1&amp;b=2")

    def test_render_candidate_fields_uses_empty_note_key_simplified_slot_for_same_form_word(self) -> None:
        template = ChineseVocabTemplate()

        fields = template.render_candidate_fields(
            CardTemplateFieldData(
                primary="\u6ccc\u5c3f",
                secondary="\u6ccc\u5c3f",
                part_of_speech_label="Verb",
                part_of_speech_key="verb",
                pronunciation="m\u00ecni\u00e0o",
                word_audio_field="",
                sentence_audio_field="",
                example_html="",
                example_translation="",
                example_source="",
                example_flag="",
                definitions=(),
                definition_source="",
                definition_flag="",
                language_notes_html="",
                image_field="",
                image_front_field="",
                notes="",
                alt_forms="",
                source="",
            )
        )

        self.assertEqual(fields["NoteKey"], "\u6ccc\u5c3f\u241f\u241fverb\u241fm\u00ecni\u00e0o")
        self.assertEqual(fields["Simplified"], "\u6ccc\u5c3f")

    def test_japanese_template_persists_example_translation(self) -> None:
        template = JapaneseVocabTemplate()

        fields = template.render_candidate_fields(
            CardTemplateFieldData(
                primary="\u732b",
                secondary="\u306d\u3053",
                part_of_speech_label="Noun",
                part_of_speech_key="noun",
                pronunciation="\u306d\u3053",
                word_audio_field="",
                sentence_audio_field="",
                example_html="\u732b\u304c\u5bdd\u3066\u3044\u308b\u3002",
                example_translation="The cat <sleeps>.",
                example_source="lexicon",
                example_flag="",
                definitions=("cat",),
                definition_source="jmdict",
                definition_flag="",
                language_notes_html="\u732b: \u306d\u3053",
                image_field="",
                image_front_field="",
                notes="",
                alt_forms="",
                source="",
            )
        )

        self.assertEqual(template.example_translation_field, "ExampleTranslation")
        self.assertEqual(
            fields["ExampleTranslation"],
            "The cat &lt;sleeps&gt;.",
        )
        self.assertIn("ExampleTranslation", template.editable_field_names())


if __name__ == "__main__":
    unittest.main()
