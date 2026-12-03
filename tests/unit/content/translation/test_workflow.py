"""Tests for profile-targeted translation workflow behavior."""

from __future__ import annotations

import unittest

from tests.helpers.japanese_translation import (
    TranslationProviderPeer,
    japanese_translation_workflow,
)
from anki_builder_app.content.translation.workflow import TranslationInputError

from tests.helpers.translation import translation_languages, NoLanguageMatch
from anki_builder_app.content.translation import (
    DetectedTranslation,
    LanguageDirectionDetector,
    TranslationAttempt,
    TranslationWorkflow,
    TranslationReading,
)


class TranslationWorkflowTests(unittest.TestCase):
    """Verify multilingual translation result wiring."""

    def test_confirmed_spelling_creates_new_result_without_changing_original(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        original = workflow.translate_message("小说家", "ja")
        self.assertEqual(original.reading_display, "小说家")
        self.assertEqual(original.source_text_for_anki, "小说家")
        self.assertEqual(original.reading.suggestion.corrected_text, "小説家")
        corrected = workflow.correct_spelling("小说家", "小説家", "ja")
        self.assertEqual(
            corrected.reading_display, "小説家（しょうせつか · shousetsuka）"
        )
        self.assertEqual(corrected.source_text_for_anki, "小説家")
        self.assertIsNone(corrected.reading.suggestion)
        self.assertEqual(original.source_text_for_anki, "小说家")
        self.assertEqual(
            provider.calls, [("小说家", "en-US", "JA"), ("小説家", "en-US", "JA")]
        )

    def test_correction_rejects_unverified_or_changed_selection_before_provider(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        for original, corrected in (
            ("小说家", "猫"),
            ("𠮷田", "吉田"),
            ("小说家です", "小説家"),
            ("小説家", "小説家"),
        ):
            with self.subTest(original=original, corrected=corrected):
                with self.assertRaises(TranslationInputError):
                    workflow.correct_spelling(original, corrected, "ja")
        self.assertEqual(provider.calls, [])

    def test_only_japanese_source_gets_spelling_suggestions(self):
        provider = TranslationProviderPeer()
        workflow = japanese_translation_workflow(provider)
        chinese = workflow.translate_message("小说家", "zh")
        self.assertIsNone(chinese.reading.suggestion)
        self.assertEqual(chinese.source_text_for_anki, "小说家")
        provider.output = "小说家"
        english = workflow.translate_message("novelist", "ja")
        self.assertEqual(english.reading_display, "小说家")
        self.assertTrue(english.reading.notice)
        self.assertIsNone(english.reading.suggestion)

    def test_selected_language_is_sent_to_provider_for_han_and_kana_without_dictionary_gate(
        self,
    ) -> None:
        class Translator:
            def __init__(self):
                self.requests = []

            def translate(self, text, target_lang, *, source_lang=None):
                self.requests.append((text, target_lang, source_lang))
                return "A spring breeze and autumn rain."

        translator = Translator()
        evidence = _FakeJapaneseTextEvidence()
        workflow = TranslationWorkflow(
            LanguageDirectionDetector(
                translation_languages(evidence=evidence), NoLanguageMatch()
            ),
            translator,
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )
        for language in ("zh", "ja"):
            for text in (
                "猫",
                "春風秋雨",
                "今天下雨，我們明天再去公園散步。",
                "猫が好きです",
                "こんにちは",
            ):
                with self.subTest(language=language, text=text):
                    result = workflow.translate_message(text, language)
                    self.assertEqual(result.card_language_code, language)
                    self.assertEqual(result.source_text_for_anki, text)
                    self.assertEqual(result.reading_display, f"{language}:{text}")
                    self.assertEqual(
                        result.direction,
                        "chinese_to_english"
                        if language == "zh"
                        else "japanese_to_english",
                    )
                    self.assertEqual(
                        translator.requests[-1], (text, "en-US", language.upper())
                    )
        self.assertEqual(evidence.calls, [])

    def test_real_workflow_retains_english_percent_override_and_unsupported_input(
        self,
    ) -> None:
        translator = _FakeTranslator(
            {"good morning": "translated", "猫": "forced English"}
        )
        workflow = TranslationWorkflow(
            LanguageDirectionDetector(
                translation_languages(evidence=_FakeJapaneseTextEvidence()),
                NoLanguageMatch(),
            ),
            translator,
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )
        for language, direction, provider_target in (
            ("zh", "english_to_chinese", "ZH"),
            ("ja", "english_to_japanese", "JA"),
        ):
            for text in ("good morning", "%good morning", "%猫"):
                with self.subTest(language=language, text=text):
                    result = workflow.translate_message(text, language)
                    self.assertEqual(result.direction, direction)
                    self.assertEqual(result.card_language_code, language)
                    self.assertEqual(
                        translator.calls[-1], (text.lstrip("%"), provider_target)
                    )
            before = list(translator.calls)
            for text in (
                "",
                "  ",
                "%",
                "12345",
                "!!!",
                "🙂",
                "Привет",
                "مرحبا",
                "hello Привет",
            ):
                with self.subTest(language=language, text=text):
                    self.assertIsNone(workflow.translate_message(text, language))
            self.assertEqual(translator.calls, before)

    def test_english_to_chinese_uses_chinese_target_and_card_language(self) -> None:
        detector = _FakeDetector(
            DetectedTranslation(
                text_to_translate="pragmatic",
                source_language="en",
                target_language="zh",
            )
        )
        translator = _FakeTranslator({"pragmatic": "\u52d9\u5be6"})
        workflow = TranslationWorkflow(
            detector=detector,
            translator=translator,
            languages=translation_languages(
                chinese=_FakeFormatter("wu4 shi2"), japanese=_FakeFormatter("ja")
            ),
        )

        result = workflow.translate_message("pragmatic", "zh")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(translator.calls, [("pragmatic", "ZH")])
        self.assertEqual(result.card_language_code, "zh")
        self.assertEqual(result.source_text_for_anki, "\u52d9\u5be6")
        self.assertEqual(result.reading_display, "wu4 shi2:\u52d9\u5be6")
        self.assertFalse(hasattr(result, "pinyin"))

    def test_english_to_japanese_uses_japanese_target_and_card_language(self) -> None:
        detector = _FakeDetector(
            DetectedTranslation(
                text_to_translate="cat",
                source_language="en",
                target_language="ja",
            )
        )
        translator = _FakeTranslator({"cat": "猫"})
        workflow = TranslationWorkflow(
            detector=detector,
            translator=translator,
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ねこ")
            ),
        )

        result = workflow.translate_message("cat", "ja")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(translator.calls, [("cat", "JA")])
        self.assertEqual(result.card_language_code, "ja")
        self.assertEqual(result.source_text_for_anki, "猫")
        self.assertEqual(result.reading_display, "ねこ:猫")

    def test_target_language_input_translates_to_english_but_keeps_source_card_language(
        self,
    ) -> None:
        detector = _FakeDetector(
            DetectedTranslation(
                text_to_translate="\u52d9\u5be6",
                source_language="zh",
                target_language="en",
            )
        )
        translator = _FakeTranslator({"\u52d9\u5be6": "pragmatic"})
        workflow = TranslationWorkflow(
            detector=detector,
            translator=translator,
            languages=translation_languages(
                chinese=_FakeFormatter("wu4 shi2"), japanese=_FakeFormatter("ja")
            ),
        )

        result = workflow.translate_message("\u52d9\u5be6", "zh")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(translator.calls, [("\u52d9\u5be6", "en-US")])
        self.assertEqual(result.card_language_code, "zh")
        self.assertEqual(result.source_text_for_anki, "\u52d9\u5be6")
        self.assertEqual(result.translated_text, "pragmatic")

    def test_japanese_input_translates_to_english_but_keeps_japanese_card_language(
        self,
    ) -> None:
        detector = _FakeDetector(
            DetectedTranslation(
                text_to_translate="\u732b",
                source_language="ja",
                target_language="en",
            )
        )
        translator = _FakeTranslator({"\u732b": "cat"})
        workflow = TranslationWorkflow(
            detector=detector,
            translator=translator,
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("\u306d\u3053")
            ),
        )

        result = workflow.translate_message("\u732b", "ja")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(translator.calls, [("\u732b", "en-US")])
        self.assertEqual(result.direction, "japanese_to_english")
        self.assertEqual(result.card_language_code, "ja")
        self.assertEqual(result.source_text_for_anki, "\u732b")
        self.assertEqual(result.translated_text, "cat")
        self.assertEqual(result.reading_display, "\u306d\u3053:\u732b")

    def test_empty_translation_is_rejected_before_presentation(self) -> None:
        detector = _FakeDetector(
            DetectedTranslation(
                text_to_translate="empty",
                source_language="en",
                target_language="zh",
            )
        )
        workflow = TranslationWorkflow(
            detector=detector,
            translator=_FakeTranslator({"empty": "  "}),
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )

        with self.assertRaisesRegex(
            ValueError, "Translation service returned empty text"
        ):
            workflow.translate_message("empty", "zh")

    def test_normalize_card_language_accepts_profile_language_names(self) -> None:
        self.assertEqual(translation_languages().study("chinese").info.code, "zh")
        self.assertEqual(translation_languages().study("japanese").info.code, "ja")

    def test_english_to_multiple_targets_returns_stable_independent_results(
        self,
    ) -> None:
        workflow = TranslationWorkflow(
            detector=_PerTargetDetector(source_language="en"),
            translator=_PerTargetTranslator(
                {"ZH": "\u52d9\u5be6", "JA": "\u5b9f\u7528\u7684"}
            ),
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )

        attempts = workflow.translate_english_to_targets(
            "pragmatic",
            ("zh", "ja"),
        )

        self.assertEqual(
            [attempt.target_language for attempt in attempts],
            ["zh", "ja"],
        )
        self.assertEqual(
            [attempt.result.translated_text for attempt in attempts if attempt.result],
            ["\u52d9\u5be6", "\u5b9f\u7528\u7684"],
        )

    def test_multiple_targets_reject_non_english_before_translation(self) -> None:
        translator = _PerTargetTranslator({"ZH": "unused", "JA": "unused"})
        workflow = TranslationWorkflow(
            detector=_PerTargetDetector(source_language="zh"),
            translator=translator,
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )

        with self.assertRaisesRegex(ValueError, "only when the source text is English"):
            workflow.translate_english_to_targets("\u52d9\u5be6", ("zh", "ja"))

        self.assertEqual(translator.calls, [])

    def test_multiple_targets_keep_success_when_other_target_fails(self) -> None:
        workflow = TranslationWorkflow(
            detector=_PerTargetDetector(source_language="en"),
            translator=_PerTargetTranslator({"ZH": "\u52d9\u5be6"}),
            languages=translation_languages(
                chinese=_FakeFormatter("zh"), japanese=_FakeFormatter("ja")
            ),
        )

        attempts = workflow.translate_english_to_targets(
            "pragmatic",
            ("zh", "ja"),
        )

        self.assertIsInstance(attempts[0], TranslationAttempt)
        self.assertIsNotNone(attempts[0].result)
        self.assertIsNone(attempts[1].result)
        self.assertIn("JA", attempts[1].error)


class _FakeDetector:
    def __init__(self, detected: DetectedTranslation) -> None:
        self.detected = detected

    def detect(self, text: str, target_language: str = "zh") -> DetectedTranslation:
        return self.detected


class _PerTargetDetector:
    def __init__(self, *, source_language: str) -> None:
        self.source_language = source_language

    def detect(self, text: str, target_language: str = "zh") -> DetectedTranslation:
        target = "ja" if target_language == "ja" else "zh"
        return DetectedTranslation(
            text_to_translate=text,
            source_language=self.source_language,
            target_language=target,
        )


class _PerTargetTranslator:
    def __init__(self, translations: dict[str, str]) -> None:
        self.translations = translations
        self.calls: list[tuple[str, str]] = []

    def translate(self, text: str, target_lang: str) -> str:
        self.calls.append((text, target_lang))
        if target_lang not in self.translations:
            raise RuntimeError(f"{target_lang} unavailable")
        return self.translations[target_lang]


class _FakeJapaneseTextEvidence:
    def __init__(self, exact_entries: set[str] | None = None) -> None:
        self.exact_entries = exact_entries or set()
        self.calls: list[str] = []

    def has_exact_entry(self, text: str) -> bool:
        self.calls.append(text)
        return text in self.exact_entries


class _FakeTranslator:
    def __init__(self, translations: dict[str, str]) -> None:
        self.translations = translations
        self.calls: list[tuple[str, str]] = []

    def translate(
        self, text: str, target_lang: str, *, source_lang: str | None = None
    ) -> str:
        self.calls.append((text, target_lang))
        return self.translations[text]


class _FakeFormatter:
    def __init__(self, label: str) -> None:
        self.label = label

    def format(self, text: str) -> str:
        return f"{self.label}:{text}"

    def analyze(self, text: str, *, suggest_correction: bool = False):
        return TranslationReading(text, self.format(text))


class TranslationExtensionTests(unittest.TestCase):
    def test_third_language_routes_both_directions_without_reading_or_action_dependencies(
        self,
    ):
        from tests.helpers.translation import spanish_translation_language
        from anki_builder_app.content.translation import LinguaTextLanguageIdentifier

        languages = translation_languages(extra=(spanish_translation_language(),))
        translator = TranslationProviderPeer()
        workflow = TranslationWorkflow(
            LanguageDirectionDetector(
                languages, LinguaTextLanguageIdentifier(languages)
            ),
            translator,
            languages,
        )
        translator.output = "Hola, ¿cómo estás?"
        english = workflow.translate_message("%hello", "SPANISH")
        self.assertEqual(
            (english.source_language.code, english.target_language.code), ("en", "es")
        )
        self.assertEqual(english.reading.display, "Hola, ¿cómo estás?")
        self.assertEqual(english.source_text_for_anki, english.translated_text)
        self.assertFalse(english.study_language.supports_cards)
        self.assertFalse(english.study_language.supports_pronunciation)
        translator.output = "How are you today?"
        spanish = workflow.translate_message("¿Cómo estás hoy?", "es")
        self.assertEqual(spanish.direction, "spanish_to_english")
        self.assertEqual(spanish.source_text_for_anki, "¿Cómo estás hoy?")
        self.assertEqual(
            translator.calls,
            [("hello", "ES", None), ("¿Cómo estás hoy?", "en-US", None)],
        )
        with self.assertRaises(TranslationInputError):
            workflow.correct_spelling("hola", "hello", "es")
        self.assertEqual(len(translator.calls), 2)


if __name__ == "__main__":
    unittest.main()


class DeepLBatchTests(unittest.TestCase):
    def test_real_adapter_sends_a_list_and_maps_each_result_in_order(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from anki_builder_app.content.translation.workflow import DeepLTranslator
        client = Mock()
        client.translate_text.return_value = [SimpleNamespace(text='Study.'), SimpleNamespace(text='Read.')]
        with patch('deepl.DeepLClient', return_value=client):
            provider = DeepLTranslator('test-key')
        self.assertEqual(provider.translate_many(('學習。', '閱讀。'), 'en-US', source_lang='ZH'), ('Study.', 'Read.'))
        client.translate_text.assert_called_once_with(['學習。', '閱讀。'], target_lang='en-US', source_lang='ZH')
        client.translate_text.return_value = [SimpleNamespace(text='missing second result')]
        with self.assertRaises(ValueError):
            provider.translate_many(('學習。', '閱讀。'), 'en-US', source_lang='ZH')
