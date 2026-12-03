"""Background pronunciation preserves the interactive recipe without logs."""

from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import patch

from anki_builder_app.audio.chinese.pipeline import build_sentence_tts_input, build_tts_input
from anki_builder_app.audio.chinese.pronunciation import prepare_sentence_tts_input, prepare_word_tts_input


class QuietPronunciationTests(unittest.TestCase):
    def test_word_inputs_match_existing_normal_generation(self):
        for term, pronunciation in (
            ("學習", "xué xí"), ("認同", "ren2 tong2"), ("認同", ""),
            ("認同", "ren2"), ("認同", "ren2 tong2 extra"), ("詞、語", "ci2 yu3"),
            ("word", "word"), ("", ""), ("學A習", "xue2 xi2"),
        ):
            with self.subTest(term=term, pronunciation=pronunciation):
                with redirect_stdout(StringIO()):
                    expected = build_tts_input(term, pronunciation)
                captured = StringIO()
                with redirect_stdout(captured):
                    actual = prepare_word_tts_input(term, pronunciation)
                self.assertEqual(actual, expected)
                self.assertEqual(captured.getvalue(), "")

    def test_sentence_inputs_match_first_target_only_without_content_diagnostics(self):
        for sentence, term, pronunciation in (
            ("我認同你的想法，也認同你。", "認同", "ren2 tong2"),
            ("我學習。", "學習", "xué xí"), ("我學習。", "學習", ""),
            ("我學習。", "", ""), ("我學習。", "認同", "ren2 tong2"),
            ("Text", "Text", "text"), ("", "", ""),
        ):
            with self.subTest(sentence=sentence, term=term, pronunciation=pronunciation):
                with redirect_stdout(StringIO()):
                    expected = build_sentence_tts_input(sentence, term, pronunciation)
                captured = StringIO()
                with redirect_stdout(captured):
                    actual = prepare_sentence_tts_input(sentence, term, pronunciation)
                self.assertEqual(actual, expected)
                self.assertEqual(captured.getvalue(), "")

    def test_unaligned_pronunciation_provider_output_keeps_simplified_text(self):
        with (
            patch("anki_builder_app.audio.chinese.pronunciation.lazy_pinyin", return_value=["ren4"]),
            patch("anki_builder_app.languages.chinese.tones.lazy_pinyin", return_value=["ren4"]),
        ):
            self.assertEqual(prepare_word_tts_input("認同", "ren2 tong2"), build_tts_input("認同", "ren2 tong2"))


if __name__ == "__main__":
    unittest.main()
