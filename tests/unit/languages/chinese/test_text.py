"""Tests for Chinese text helpers."""

from __future__ import annotations

import unittest

from anki_builder_app.languages.chinese.text import contains_cjk, is_cjk, strip_html_for_tts


class ChineseTextTests(unittest.TestCase):
    def test_strip_html_for_tts_unescapes_entities(self) -> None:
        self.assertEqual(strip_html_for_tts("<b>認同</b>&amp;支持"), "認同&支持")

    def test_contains_cjk_detects_common_and_extension_ranges(self) -> None:
        self.assertTrue(is_cjk("認"))
        self.assertTrue(contains_cjk("abc認同"))
        self.assertFalse(contains_cjk("abc"))


if __name__ == "__main__":
    unittest.main()
