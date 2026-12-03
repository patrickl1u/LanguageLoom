"""Tests for Chinese IndexTTS pronunciation helpers."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.languages.chinese import tones


class ToneTtsInputTests(unittest.TestCase):
    """Verify text-to-TTS pronunciation input normalization."""

    def test_tone_number_audio_inputs_accept_valid_forms_and_reject_invalid(self) -> None:
        self.assertEqual(tones.tone_number_input_to_tts_input("ren2tong2"), "REN2TONG2")
        self.assertEqual(tones.tone_number_input_to_tts_input("lu:4 nv3"), "LU4NV3")
        self.assertEqual(tones.tone_number_input_to_tts_input(""), "")
        self.assertEqual(tones.tone_number_input_to_tts_input("ren"), "")

        self.assertEqual(tones.edit_audio_input_to_tts_input("\u8a8d tong2"), "\u8a8dTONG2")
        self.assertEqual(tones.edit_audio_input_to_tts_input("bad!"), "")
        self.assertEqual(tones.sentence_pronunciation_to_tts_input("hello |en:test| ma5"), "hello|en:test|MA5")
        self.assertEqual(tones.pinyin_update_for_audio_input("ren2 tong2"), {"Pinyin": "r\u00e9n t\u00f3ng"})
        self.assertEqual(tones.pinyin_update_for_audio_input("\u8a8d tong2"), {})

    def test_word_and_sentence_tts_hints_only_when_pinyin_disagrees(self) -> None:
        with (
            patch.object(tones, "to_simplified", side_effect=lambda value: value.replace("\u8a8d", "\u8ba4")),
            patch.object(tones, "lazy_pinyin", return_value=["ren4", "tong2"]),
        ):
            self.assertEqual(tones.build_word_tts_input("\u8a8d\u540c", ""), "\u8ba4\u540c")
            self.assertEqual(tones.build_word_tts_input("\u8a8d\u540c", "ren4 tong2"), "\u8ba4\u540c")
            self.assertEqual(tones.build_word_tts_input("\u8a8d\u540c", "ren2 tong2"), "REN2\u540c")
            self.assertEqual(
                tones.build_sentence_tts_input("\u6211\u8a8d\u540c\u3002", "\u8a8d\u540c", "ren2 tong2"),
                "\u6211REN2\u540c\u3002",
            )

        with (
            patch.object(tones, "to_simplified", side_effect=lambda value: value),
            patch.object(tones, "lazy_pinyin", return_value=["ren4"]),
        ):
            self.assertEqual(tones.build_word_tts_input("\u8a8d\u540c", "ren4 tong2"), "\u8a8d\u540c")


if __name__ == "__main__":
    unittest.main()
