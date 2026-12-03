"""Explicit offline translation composition and language metadata for tests."""

from anki_builder_app.content.translation import (
    PlainTranslationReadings,
    TranslationLanguage,
    TranslationLanguageInfo,
    TranslationLanguageRegistry,
    TranslationSourceRules,
)
from anki_builder_app.languages.chinese.translation import (
    chinese_translation_source_rules,
)
from anki_builder_app.languages.ja.translation_readings import (
    KANA_PATTERN,
    HAN_KANA_PATTERN,
)


class NoLanguageMatch:
    def identify(self, text):
        return None


def translation_languages(chinese=None, japanese=None, evidence=None, extra=()):
    return TranslationLanguageRegistry(
        (
            TranslationLanguage(
                TranslationLanguageInfo("en", "English", "english", "EN", "en-US"),
                PlainTranslationReadings(),
                TranslationSourceRules(),
            ),
            TranslationLanguage(
                TranslationLanguageInfo(
                    "zh",
                    "Chinese",
                    "chinese",
                    "ZH",
                    "ZH",
                    ("chinese", "cn"),
                    "chinese",
                    True,
                    True,
                ),
                chinese or PlainTranslationReadings(),
                chinese_translation_source_rules(),
            ),
            TranslationLanguage(
                TranslationLanguageInfo(
                    "ja",
                    "Japanese",
                    "japanese",
                    "JA",
                    "JA",
                    ("japanese", "jp"),
                    "japanese",
                    True,
                    True,
                ),
                japanese or PlainTranslationReadings(),
                TranslationSourceRules(
                    HAN_KANA_PATTERN,
                    KANA_PATTERN,
                    evidence.has_exact_entry if evidence else None,
                ),
            ),
            *extra,
        ),
        pivot="en",
        default_study="zh",
    )


def language_info(code):
    return translation_languages().get(code).info


def spanish_translation_language(readings=None):
    """A test-only translation language with no card or audio implementation."""
    return TranslationLanguage(
        TranslationLanguageInfo("es", "Spanish", "spanish", "ES", "ES", ("spanish",)),
        readings or PlainTranslationReadings(),
        TranslationSourceRules(),
    )
