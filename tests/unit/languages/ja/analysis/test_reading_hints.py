"""Japanese reading completeness and confirmed spelling evidence."""
from __future__ import annotations

from dataclasses import replace
import unittest
from unittest.mock import patch

from anki_builder_app.composition.audio_provider import AudioProvider
from anki_builder_app.languages.chinese.script import cc_s2t
from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken, tokenize
from anki_builder_app.languages.ja.analysis.reading_hints import (
    JapaneseReadingService, JapaneseVariantCandidates, romanize_kana,
)
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource, InstalledJamdictClientFactory
from anki_builder_app.languages.ja.translation import JmDictJapaneseTextEvidence


class _Dictionary:
    def __init__(self, readings=None):
        self.readings = readings or {"小説家": ("しょうせつか",), "図書館": ("としょかん",)}

    def exact_readings(self, text):
        return self.readings.get(text, ())


def reading_service(dictionary=None):
    return JapaneseReadingService(
        dictionary or _Dictionary(), JapaneseVariantCandidates(cc_s2t), tokenize, romanize_kana, AudioProvider().japanese_furigana_alignment(),
    )


class JapaneseReadingHintTests(unittest.TestCase):
    def test_known_words_have_kana_and_complete_romaji(self):
        service = reading_service()
        for word, kana, romaji in (("小説家", "しょうせつか", "shousetsuka"), ("食べる", "たべる", "taberu"), ("バット", "ばっと", "batto")):
            with self.subTest(word=word):
                result = service.analyze(word, suggest_correction=True)
                self.assertEqual(result.display, f"{word}（{kana} · {romaji}）")
                self.assertEqual(result.guidance, "")
                self.assertIsNone(result.suggestion)

    def test_unknown_text_is_intact_and_verified_suggestion_uses_whole_han_run(self):
        service = reading_service()
        for original, corrected, kana in (("小说家", "小説家", "しょうせつか"), ("小說家", "小説家", "しょうせつか"), ("图书馆", "図書館", "としょかん")):
            with self.subTest(original=original):
                result = service.analyze(original, suggest_correction=True)
                self.assertEqual(result.display, original)
                self.assertIn("Reading unavailable", result.guidance)
                self.assertEqual(result.suggestion.corrected_text, corrected)
                self.assertEqual(result.suggestion.kana, kana)
                self.assertEqual(result.suggestion.original_text, original)
                self.assertIsNone(service.analyze(original).suggestion)

    def test_real_jmdict_uses_current_readings_but_excludes_explicitly_obsolete_reading(self):
        dictionary = JmDictJapaneseTextEvidence(JapaneseJmDictSource(InstalledJamdictClientFactory()))
        service = reading_service(dictionary)
        self.assertEqual(dictionary.exact_readings("図書館"), ("としょかん",))
        for text, candidate in (("小说家", "小説家"), ("图书馆", "図書館")):
            self.assertEqual(service.analyze(text, suggest_correction=True).suggestion.corrected_form, candidate)

    def test_sentence_correction_preserves_every_other_character(self):
        text = '「小说家」です。\nHello!'
        result = reading_service().analyze(text, suggest_correction=True)
        self.assertEqual(result.display, text)
        self.assertEqual(result.suggestion.corrected_text, '「小説家」です。\nHello!')

    def test_unknown_names_multiple_runs_long_runs_and_chinese_sentences_have_no_suggestion(self):
        for text in ("𠮷田", "㐀", "小说家と图书馆", "她是小说家", "说" * 33):
            with self.subTest(text=text):
                result = reading_service().analyze(text, suggest_correction=True)
                self.assertEqual(result.display, text)
                self.assertTrue(result.unresolved)
                self.assertIsNone(result.suggestion)
                self.assertNotIn("invalid Japanese", result.guidance)

    def test_punctuation_and_whitespace_survive_annotation(self):
        text = '「猫」\n  バット!'
        result = reading_service().analyze(text)
        self.assertEqual("".join(span.text for span in result.spans), text)
        self.assertIn('」\n  バット', result.display)

    def test_missing_ambiguous_or_failing_dictionary_never_guesses(self):
        for readings in ({"other": ("ねこ",)}, {"小説家": ("しょうせつか", "しょうせっか")}):
            result = reading_service(_Dictionary(readings)).analyze("小说家", suggest_correction=True)
            self.assertIsNone(result.suggestion)
        def unavailable(_text):
            raise RuntimeError("private dictionary error")
        dictionary = _Dictionary()
        dictionary.exact_readings = unavailable
        result = reading_service(dictionary).analyze("小说家", suggest_correction=True)
        self.assertEqual(result.display, "小说家")
        self.assertIsNone(result.suggestion)

    def test_multiple_verified_spellings_and_conversion_failure_are_not_suggestions(self):
        class Variants:
            def candidates(self, text):
                return ("小説家", "図書館")
        service = replace(reading_service(), variants=Variants())
        self.assertIsNone(service.analyze("小说家", suggest_correction=True).suggestion)
        with patch("anki_builder_app.languages.ja.analysis.reading_hints._japanese_variant_mapping", side_effect=OSError):
            self.assertIsNone(reading_service().analyze("小说家", suggest_correction=True).suggestion)

    def test_tokenizer_failure_or_dropped_characters_preserves_input(self):
        def fail(_text):
            raise RuntimeError("private failure")
        for tokenizer in (fail, lambda text: [JapaneseToken("田", "田", "田", "た", ("名詞",))]):
            result = replace(reading_service(), tokenize=tokenizer).analyze("𠮷田", suggest_correction=True)
            self.assertTrue(result.unavailable)
            self.assertEqual(result.display, "𠮷田")
            self.assertIsNone(result.suggestion)

    def test_romaji_failure_keeps_known_kana_and_does_not_misclassify_reading(self):
        def fail(_text):
            raise ImportError
        result = replace(reading_service(), romanize=fail).analyze("猫")
        self.assertEqual(result.display, "猫（ねこ）")
        self.assertEqual(result.unresolved, ())
        self.assertIn("Romaji is unavailable", result.guidance)

    def test_converter_must_account_for_all_original_kana(self):
        class Converter:
            def convert(self, text):
                return [{"orig": "ね", "hepburn": "ne"}]
        with patch("anki_builder_app.languages.ja.analysis.reading_hints._kakasi", return_value=Converter()):
            self.assertEqual(romanize_kana("ねこ"), "")
        self.assertEqual(romanize_kana("𠮷田"), "")
