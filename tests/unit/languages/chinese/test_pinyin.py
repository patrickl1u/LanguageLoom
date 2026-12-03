"""Tests for Chinese pinyin parsing and display helpers."""

from __future__ import annotations

from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.languages.chinese import pinyin


class PinyinHelperTests(unittest.TestCase):
    """Verify tone-mark and tone-number conversion edge cases."""

    def test_tone_mark_and_number_conversion_handles_vowels_and_neutral_tone(self) -> None:
        self.assertEqual(pinyin.tone_mark_to_number("r\u00e9n"), "ren2")
        self.assertEqual(pinyin.tone_mark_to_number("ma"), "ma")
        self.assertEqual(pinyin.syllable_num_to_mark("hao3"), "h\u01ceo")
        self.assertEqual(pinyin.syllable_num_to_mark("mei2"), "m\u00e9i")
        self.assertEqual(pinyin.syllable_num_to_mark("jiu4"), "ji\u00f9")
        self.assertEqual(pinyin.syllable_num_to_mark("lv4"), "l\u01dc")
        self.assertEqual(pinyin.syllable_num_to_mark("ng2"), "ng")
        self.assertEqual(pinyin.tone_numbers_to_marks("ren2tong2 ma5"), "r\u00e9n t\u00f3ng ma")

    def test_split_pinyin_uses_spaces_tokenizer_and_value_error_fallback(self) -> None:
        self.assertEqual(pinyin.split_pinyin("ren tong"), ["ren", "tong"])
        tokenizer = Mock()
        tokenizer.tokenize.return_value = ["ren", "tong"]
        with patch.object(pinyin, "_get_pinyin_tokenizer", return_value=tokenizer):
            self.assertEqual(pinyin.split_pinyin("rentong"), ["ren", "tong"])

        tokenizer.tokenize.side_effect = ValueError("bad token")
        with patch.object(pinyin, "_get_pinyin_tokenizer", return_value=tokenizer):
            self.assertEqual(pinyin.split_pinyin("bad"), ["bad"])

    def test_uppercase_and_lazy_join_delegate_to_pypinyin(self) -> None:
        self.assertEqual(pinyin.syllables_to_uppercase_nospace(["r\u00e9n", "t\u00f3ng"]), "REN2TONG2")
        with patch.object(pinyin, "lazy_tone_pinyin", return_value=["r\u00e9n", "t\u00f3ng"]):
            self.assertEqual(pinyin.joined_lazy_tone_pinyin("\u8a8d\u540c"), "r\u00e9n t\u00f3ng")

    def test_tokenizer_is_loaded_once_through_the_typed_adapter(self) -> None:
        tokenizer = Mock()
        factory = Mock(return_value=tokenizer)
        module = ModuleType("py_pinyin_split")
        module.PinyinTokenizer = factory
        pinyin._get_pinyin_tokenizer.cache_clear()
        try:
            with patch.dict("sys.modules", {"py_pinyin_split": module}):
                self.assertIs(pinyin._get_pinyin_tokenizer(), tokenizer)
                self.assertIs(pinyin._get_pinyin_tokenizer(), tokenizer)
        finally:
            pinyin._get_pinyin_tokenizer.cache_clear()
        factory.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
