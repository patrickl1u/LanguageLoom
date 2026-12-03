"""Tests for interface-neutral editable note state."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.templates import CardTemplate, ChineseVocabTemplate, EditStateFieldMap
from anki_builder_app.deck_content.workflows.note_state import NoteEditState, format_edit_card, strip_html


TRAD_WUSHI = "\u52d9\u5be6"
SIMP_WUSHI = "\u52a1\u5b9e"
PINYIN_WUSHI = "w\u00f9 sh\u00ed"


class NoteStateTests(unittest.TestCase):
    """Verify template-neutral note state parsing and formatting."""

    def test_strip_html_unescapes_entities_and_removes_tags(self) -> None:
        self.assertEqual(strip_html(" <b>one &amp; two</b> "), "one & two")

    def test_format_edit_card_includes_core_fields(self) -> None:
        template = ChineseVocabTemplate()
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={
                "Traditional": TRAD_WUSHI,
                "Simplified": SIMP_WUSHI,
                "Definition": "practical; pragmatic",
                "ExampleFrag": f"<b>{TRAD_WUSHI}</b> \u7684\u65b9\u6cd5",
                "Pinyin": PINYIN_WUSHI,
                "POS": "Adj",
                "Audio": "[sound:word.mp3]",
                "SentenceAudio": "",
            },
            revision="revision-1",
            template_id=template.template_id,
        )

        text = format_edit_card(state, template)

        self.assertIn(TRAD_WUSHI, text)
        self.assertIn(SIMP_WUSHI, text)
        self.assertIn("Adj", text)
        self.assertIn("practical", text)
        self.assertIn("Images: Back missing  Front missing", text)
        self.assertIn("Word audio: present", text)
        self.assertIn("Sentence audio: missing", text)

    def test_format_edit_card_unescapes_pinyin_entities(self) -> None:
        template = ChineseVocabTemplate()
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={
                "Traditional": "\u5fc3\u5b89\u7406\u5f97",
                "Simplified": "\u5fc3\u5b89\u7406\u5f97",
                "Pinyin": "x\u012bn&#x27;\u0101nl\u01d0d\u00e9",
                "POS": "Idiom",
            },
            revision="revision-1",
            template_id=template.template_id,
        )

        text = format_edit_card(state, template)

        self.assertIn("Pinyin: `x\u012bn'\u0101nl\u01d0d\u00e9`", text)
        self.assertNotIn("&#x27;", text)

    def test_fields_for_template_does_not_backfill_legacy_display_slots(self) -> None:
        template = ChineseVocabTemplate()
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={},
            revision="revision-1",
            template_id=template.template_id,
        )

        self.assertEqual(state.fields_for_template(template), {"NoteKey": "key"})

    def test_note_edit_state_does_not_accept_template_object(self) -> None:
        with self.assertRaisesRegex(TypeError, "card_template"):
            NoteEditState(
                note_id=1,
                note_key="key",
                fields={},
                revision="revision-1",
                card_template=ChineseVocabTemplate(),
            )

    def test_format_edit_card_uses_explicit_card_template(self) -> None:
        template = _custom_template()
        state = NoteEditState(
            note_id=1,
            note_key="custom-key",
            fields={
                "Expression": "custom-expression",
                "Reading": "custom-reading",
                "PartOfSpeech": "Adj",
                "Pronunciation": "custom-pronunciation",
                "Meaning": "custom meaning",
                "Sample": "<b>custom</b> sample",
            },
            revision="revision-1",
            profile_id="profile-a",
            template_id="custom-template",
            display_label="custom-expression (custom-reading)",
        )

        text = format_edit_card(state, template)

        self.assertIn("custom-expression", text)
        self.assertIn("custom-reading", text)
        self.assertIn("Pronunciation: `custom-pronunciation`", text)
        self.assertIn("Definition: custom meaning", text)
        self.assertIn("Example: custom sample", text)
        self.assertNotIn("Images:", text)
        self.assertEqual(state.profile_id, "profile-a")
        self.assertEqual(state.template_id, "custom-template")
        self.assertEqual(state.display_label, "custom-expression (custom-reading)")

    def test_from_template_uses_template_parsed_fields(self) -> None:
        template = _custom_template()
        fields = {
            "Key": "custom-key",
            "Expression": "custom-expression",
            "Reading": "custom-reading",
            "PartOfSpeech": "Adj",
            "Pronunciation": "custom-pronunciation",
        }

        state = NoteEditState.from_template(
            note_id=7,
            fields=fields,
            revision="revision-1",
            card_template=template,
            profile_id="profile-a",
        )

        self.assertEqual(state.note_id, 7)
        self.assertEqual(state.note_key, "custom-key")
        self.assertEqual(state.revision, "revision-1")
        values = state.template_values(template)
        self.assertEqual(values.primary, "custom-expression")
        self.assertEqual(values.secondary, "custom-reading")
        self.assertEqual(values.part_of_speech, "Adj")
        self.assertEqual(values.pronunciation, "custom-pronunciation")
        self.assertEqual(state.profile_id, "profile-a")
        self.assertEqual(state.template_id, "custom-template")
        self.assertEqual(state.display_label, "custom-expression (custom-reading)")
        self.assertEqual(state.fields, fields)
        self.assertIsNot(state.fields, fields)


def _custom_template() -> CardTemplate:
    return CardTemplate(
        template_id="custom-template",
        required_fields=("Expression", "Reading", "Meaning", "Sample"),
        note_key_field="Key",
        lookup_fields=("Expression",),
        edit_state_fields=EditStateFieldMap(
            primary="Expression",
            secondary="Reading",
            part_of_speech="PartOfSpeech",
            pronunciation="Pronunciation",
        ),
        definition_field="Meaning",
        example_field="Sample",
        word_audio_field=None,
        sentence_audio_field=None,
        image_fields=(),
        pronunciation_label="Pronunciation",
    )


if __name__ == "__main__":
    unittest.main()
