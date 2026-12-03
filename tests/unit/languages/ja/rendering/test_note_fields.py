"""Tests for Japanese note-field rendering."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken
from anki_builder_app.languages.ja.rendering import note_fields


class JapaneseNoteFieldRenderingTests(unittest.TestCase):
    def test_raw_sentence_removes_ruby_readings_tags_and_entities(self) -> None:
        rendered = "<ruby>猫<rp>(</rp><rt>ねこ</rt><rp>)</rp></ruby> &amp; dog"
        self.assertEqual(note_fields.raw_sentence_for_audio(rendered), "猫 & dog")

    def test_breakdown_falls_back_to_escaped_kana(self) -> None:
        with patch.object(
            note_fields.morphology,
            "tokenize",
            side_effect=RuntimeError("dictionary unavailable"),
        ):
            self.assertEqual(note_fields.char_breakdown("猫", "ねこ"), "Kana: ねこ")
            self.assertEqual(note_fields.char_breakdown("猫", "猫"), "")

    def test_character_breakdown_uses_token_readings(self) -> None:
        tokens = [
            JapaneseToken("この", "この", "此の", "この", ("連体詞",)),
            JapaneseToken("腐っ", "腐る", "腐る", "くさっ", ("動詞",)),
            JapaneseToken("た", "た", "た", "た", ("助動詞",)),
            JapaneseToken("世界", "世界", "世界", "せかい", ("名詞",)),
        ]

        with patch.object(note_fields.morphology, "tokenize", return_value=tokens):
            result = note_fields.char_breakdown(
                "この腐った世界",
                "このくさったせかい",
            )

        self.assertEqual(result, "腐っ: くさっ<br>世界: せかい")

    def test_bold_term_highlights_first_matching_form_or_renders_plain_ruby(self) -> None:
        with patch.object(
            note_fields,
            "render_ruby_text",
            side_effect=lambda value: f"<ruby>{value}<rt>reading</rt></ruby>",
        ):
            highlighted = note_fields.bold_term_in_example("猫とねこ", "猫", "ねこ")
            plain = note_fields.bold_term_in_example("犬", "猫", "ねこ")

        self.assertIn('<b><span style="color: #e8a0a0;">猫</span></b>', highlighted)
        self.assertNotIn("<ruby>猫<rt>", highlighted)
        self.assertIn("<rt>reading</rt>", highlighted)
        self.assertEqual(plain, "<ruby>犬<rt>reading</rt></ruby>")


if __name__ == "__main__":
    unittest.main()
