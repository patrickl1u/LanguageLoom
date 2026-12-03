"""Tests for Chinese pinyin display formatting."""

from __future__ import annotations

import unittest

from anki_builder_app.languages.chinese.formatting import PinyinFormatter


class PinyinFormatterTests(unittest.TestCase):
    """Verify character-level pinyin annotations."""

    def test_numbers_do_not_shift_pinyin_alignment(self) -> None:
        formatter = PinyinFormatter()
        text = "4日，有至少12个来自一个情报机构的秘密警察变节，这似乎是巴沙尔核心圈的首次叛变"

        result = formatter.format(text)

        self.assertIn("4日 (rì)\t", result)
        self.assertIn("12个 (gè)\t", result)
        self.assertIn("来 (lái)\t自 (zì)\t", result)
        self.assertIn("节 (jié)\t，", result)
        self.assertIn("叛 (pàn)\t变 (biàn)\t", result)
        self.assertNotIn("1 (12)", result)
        self.assertNotIn("2 (gè)", result)
        self.assertNotIn("， (zhè)", result)

    def test_ascii_inside_sentence_is_preserved(self) -> None:
        formatter = PinyinFormatter()

        result = formatter.format("|en:CO2|似乎是温室气体。")

        self.assertIn("|en:CO2|", result)
        self.assertIn("似 (sì)\t乎 (hū)\t", result)
        self.assertIn("。", result)
        self.assertNotIn("C (", result)


if __name__ == "__main__":
    unittest.main()
