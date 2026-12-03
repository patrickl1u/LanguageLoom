"""Literal Edge edit input never becomes IndexTTS control syntax."""

import unittest
import unicodedata

from anki_builder_app.languages.chinese.spoken_text import validate_spoken_text


class SpokenTextTests(unittest.TestCase):
    def test_preserves_literal_chinese_punctuation_numbers_and_english(self):
        for text in ("航", "這一航很長。", "今天 25°C，CO2 與 AI。", "hello 中文！", "請印 A4 紙。", "MP3、B2、a4、CO2、iPhone15", "café 中文"):
            with self.subTest(text=text):
                self.assertEqual(validate_spoken_text(f" {text} "), text)

    def test_rejects_controls_and_empty_input(self):
        for text in ("", " ", "hang2", "HANG2", "háng", "HÁNG", "ren2tong2", "認tong2", "lü4", "lu:4", "|en:CO2|", '<phoneme ph="hang2">行</phoneme>'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_spoken_text(text)

    def test_rejects_long_and_decomposed_pinyin_without_search_limits(self):
        for text in ("wǒmenjīntiānláizhèlǐ", "WǑMENJĪNTIĀNLÁIZHÈLǏ", "women1jintian1lai2zhe4li3", "請讀 wǒmenjīntiānláizhèlǐ。"):
            for normalized in (text, unicodedata.normalize("NFD", text)):
                with self.subTest(text=normalized), self.assertRaises(ValueError):
                    validate_spoken_text(normalized)
