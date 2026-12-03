"""Tests for Japanese morphology helpers."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.languages.ja.analysis import morphology
from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken


class JapaneseMorphologyTests(unittest.TestCase):
    def test_token_properties_classify_content_and_punctuation(self) -> None:
        content = _token("猫", "猫", "ネコ", "名詞")
        punctuation = _token("。", "。", "", "補助記号")

        self.assertEqual(content.main_pos, "名詞")
        self.assertTrue(content.is_content)
        self.assertFalse(content.is_punctuation)
        self.assertTrue(punctuation.is_punctuation)

    def test_lookup_candidates_cover_blank_failure_single_and_multiple_tokens(self) -> None:
        self.assertEqual(morphology.dictionary_lookup_candidates(" "), [])
        with patch.object(morphology, "tokenize", side_effect=RuntimeError("tokenizer")):
            self.assertEqual(morphology.dictionary_lookup_candidates(" cats "), ["cats"])
        single = _token("食べた", "食べる", "食べる", "動詞")
        with patch.object(morphology, "tokenize", return_value=[single]):
            self.assertEqual(morphology.dictionary_lookup_candidates("食べた"), ["食べた", "食べる"])
        multiple = [
            _token("猫", "猫", "ネコ", "名詞"),
            _token("。", "。", "", "補助記号"),
        ]
        with patch.object(morphology, "tokenize", return_value=multiple):
            self.assertEqual(morphology.dictionary_lookup_candidates("猫。"), ["猫。", "猫"])

    def test_lookup_candidates_do_not_replace_multi_content_phrase_identity(
        self,
    ) -> None:
        tokens = [
            _token("この", "この", "この", "連体詞"),
            _token("腐っ", "腐る", "くさっ", "動詞"),
            _token("た", "た", "た", "助動詞"),
            _token("世界", "世界", "せかい", "名詞"),
        ]

        with patch.object(morphology, "tokenize", return_value=tokens):
            candidates = morphology.dictionary_lookup_candidates(
                "この腐った世界"
            )

        self.assertEqual(candidates, ["この腐った世界"])

    def test_lookup_candidates_preserve_safe_inflection_normalization(
        self,
    ) -> None:
        inflected_verb = [
            _token("食べ", "食べる", "たべ", "動詞"),
            _token("た", "た", "た", "助動詞"),
        ]
        connective_form = [
            _token("食べ", "食べる", "たべ", "動詞"),
            _token(
                "て",
                "て",
                "て",
                "助詞",
                sub_pos="接続助詞",
            ),
        ]

        with patch.object(
            morphology,
            "tokenize",
            return_value=inflected_verb,
        ):
            self.assertEqual(
                morphology.dictionary_lookup_candidates("食べた"),
                ["食べた", "食べる"],
            )
        with patch.object(
            morphology,
            "tokenize",
            return_value=connective_form,
        ):
            self.assertEqual(
                morphology.dictionary_lookup_candidates("食べて"),
                ["食べて", "食べる"],
            )

    def test_lookup_candidates_do_not_reduce_noun_copula_phrase(self) -> None:
        tokens = [
            _token("世界", "世界", "せかい", "名詞"),
            _token("で", "だ", "で", "助動詞"),
        ]

        with patch.object(morphology, "tokenize", return_value=tokens):
            candidates = morphology.dictionary_lookup_candidates("世界で")

        self.assertEqual(candidates, ["世界で"])

    def test_lookup_candidates_reject_non_inflectional_particle_suffix(
        self,
    ) -> None:
        tokens = [
            _token("食べ", "食べる", "たべ", "動詞"),
            _token(
                "を",
                "を",
                "を",
                "助詞",
                sub_pos="格助詞",
            ),
        ]

        with patch.object(morphology, "tokenize", return_value=tokens):
            candidates = morphology.dictionary_lookup_candidates("食べを")

        self.assertEqual(candidates, ["食べを"])

    def test_lookup_candidates_reject_inflectional_tokens_before_content(
        self,
    ) -> None:
        tokens = [
            _token("た", "た", "た", "助動詞"),
            _token("食べる", "食べる", "たべる", "動詞"),
        ]

        with patch.object(morphology, "tokenize", return_value=tokens):
            candidates = morphology.dictionary_lookup_candidates("た食べる")

        self.assertEqual(candidates, ["た食べる"])

    def test_pos_label_uses_expression_for_nonlexical_multi_token_input(
        self,
    ) -> None:
        phrase_tokens = [
            _token("この", "この", "この", "連体詞"),
            _token("腐っ", "腐る", "くさっ", "動詞"),
            _token("た", "た", "た", "助動詞"),
            _token("世界", "世界", "せかい", "名詞"),
        ]
        inflected_tokens = [
            _token("食べ", "食べる", "たべ", "動詞"),
            _token("た", "た", "た", "助動詞"),
        ]

        with patch.object(morphology, "tokenize", return_value=phrase_tokens):
            self.assertEqual(
                morphology.pos_label_for_text("この腐った世界"),
                "Expression",
            )
        with patch.object(morphology, "tokenize", return_value=inflected_tokens):
            self.assertEqual(morphology.pos_label_for_text("食べた"), "Verb")
        with patch.object(
            morphology,
            "tokenize",
            return_value=[_token("。", "。", "", "補助記号")],
        ):
            self.assertEqual(morphology.pos_label_for_text("。"), "")

    def test_reading_and_pos_helpers_cover_kana_failures_and_content_selection(self) -> None:
        self.assertEqual(morphology.reading_for_text(" "), "")
        self.assertEqual(morphology.reading_for_text("ネコ"), "ネコ")
        with patch.object(morphology, "tokenize", side_effect=RuntimeError("tokenizer")):
            self.assertEqual(morphology.reading_for_text("猫"), "")
            self.assertEqual(morphology.pos_label_for_text("猫"), "")
        tokens = [_token("。", "。", "", "補助記号"), _token("猫", "猫", "ねこ", "名詞")]
        with patch.object(morphology, "tokenize", return_value=tokens):
            self.assertEqual(morphology.reading_for_text("猫。"), "ねこ")
            self.assertEqual(morphology.pos_label_for_text("猫。"), "Noun")

    def test_display_pos_maps_all_supported_sudachi_categories(self) -> None:
        cases = [
            (("名詞", "", "サ変可能"), "Noun / Suru Verb"),
            (("名詞",), "Noun"),
            (("動詞", "", "", "", "サ行変格"), "Suru Verb"),
            (("動詞",), "Verb"),
            (("形容詞",), "I-adjective"),
            (("形状詞",), "Na-adjective"),
            (("副詞",), "Adverb"),
            (("連体詞",), "Pre-noun Adjectival"),
            (("感動詞",), "Interjection"),
            (("助詞",), "Particle"),
            (("助動詞",), "Auxiliary"),
            (("接頭辞",), "Prefix"),
            (("接尾辞",), "Suffix"),
            (("未知",), "未知"),
            ((), ""),
        ]
        for pos, expected in cases:
            with self.subTest(pos=pos):
                self.assertEqual(morphology.display_sudachi_pos(pos), expected)

    def test_katakana_to_hiragana_strips_input(self) -> None:
        self.assertEqual(morphology.katakana_to_hiragana(" ネコ "), "ねこ")


def _token(
    surface: str,
    dictionary: str,
    reading: str,
    main_pos: str,
    *,
    sub_pos: str = "",
) -> JapaneseToken:
    return JapaneseToken(
        surface,
        dictionary,
        dictionary,
        reading,
        (main_pos, sub_pos),
    )


if __name__ == "__main__":
    unittest.main()
