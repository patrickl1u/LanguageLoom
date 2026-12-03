"""The translation registry must permit extension without implicit fallbacks."""

from dataclasses import replace
import unittest

from anki_builder_app.content.translation import TranslationLanguageRegistry
from tests.helpers.translation import (
    translation_languages,
    spanish_translation_language,
)


class TranslationLanguageRegistryTests(unittest.TestCase):
    def test_registered_aliases_and_stable_target_order(self):
        registry = translation_languages(extra=(spanish_translation_language(),))
        self.assertEqual(
            [language.info.code for language in registry.study_languages()],
            ["zh", "ja", "es"],
        )
        self.assertEqual(registry.study(" Chinese ").info.code, "zh")
        self.assertEqual(registry.study("SPANISH").info.name, "Spanish")
        self.assertEqual(registry.pivot.info.provider_target, "en-US")
        self.assertEqual(registry.default_study.info.code, "zh")
        for code in ("en", "unknown", ""):
            with self.subTest(code=code), self.assertRaises(ValueError):
                registry.study(code)

    def test_conflicting_aliases_and_invalid_defaults_fail_at_composition(self):
        languages = translation_languages().all()
        spanish = spanish_translation_language()
        duplicate_alias = replace(spanish, info=replace(spanish.info, aliases=("JA",)))
        for entries, pivot, default in (
            (languages + (duplicate_alias,), "en", "zh"),
            (languages + (languages[1],), "en", "zh"),
            (languages, "missing", "zh"),
            (languages, "en", "en"),
        ):
            with (
                self.subTest(pivot=pivot, default=default),
                self.assertRaises(ValueError),
            ):
                TranslationLanguageRegistry(entries, pivot=pivot, default_study=default)
