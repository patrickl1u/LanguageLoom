"""Tests for Japanese ruby rendering helpers."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken
from anki_builder_app.languages.ja.rendering import ruby


class JapaneseRubyRenderingTests(unittest.TestCase):
    """Verify Japanese ruby HTML rendering."""

    def test_render_ruby_text_returns_empty_for_empty_input(self) -> None:
        self.assertEqual(ruby.render_ruby_text(""), "")

    def test_render_ruby_text_wraps_kanji_with_reading(self) -> None:
        tokens = [JapaneseToken("\u732b", "\u732b", "\u732b", "\u306d\u3053", ("\u540d\u8a5e",))]

        with patch("anki_builder_app.languages.ja.rendering.ruby.morphology.tokenize", return_value=tokens):
            result = ruby.render_ruby_text("\u732b")

        self.assertEqual(result, "<ruby>\u732b<rt>\u306d\u3053</rt></ruby>")

    def test_render_ruby_text_splits_kanji_from_kana_suffix(self) -> None:
        tokens = [
            JapaneseToken(
                "\u98df\u3079\u308b",
                "\u98df\u3079\u308b",
                "\u98df\u3079\u308b",
                "\u305f\u3079\u308b",
                ("\u52d5\u8a5e",),
            )
        ]

        with patch("anki_builder_app.languages.ja.rendering.ruby.morphology.tokenize", return_value=tokens):
            result = ruby.render_ruby_text("\u98df\u3079\u308b")

        self.assertEqual(result, "<ruby>\u98df<rt>\u305f</rt></ruby>\u3079\u308b")

    def test_render_ruby_text_escapes_plain_text_when_tokenizer_fails(self) -> None:
        with patch("anki_builder_app.languages.ja.rendering.ruby.morphology.tokenize", side_effect=RuntimeError):
            result = ruby.render_ruby_text("<\u732b>")

        self.assertEqual(result, "&lt;\u732b&gt;")

    def test_render_ruby_text_escapes_tokens_without_ruby_readings(self) -> None:
        tokens = [JapaneseToken("<tag>", "<tag>", "<tag>", "<tag>", ("\u540d\u8a5e",))]

        with patch("anki_builder_app.languages.ja.rendering.ruby.morphology.tokenize", return_value=tokens):
            result = ruby.render_ruby_text("<tag>")

        self.assertEqual(result, "&lt;tag&gt;")


if __name__ == "__main__":
    unittest.main()
