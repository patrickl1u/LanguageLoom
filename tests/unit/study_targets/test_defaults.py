"""Tests for configured study-target language defaults."""

from __future__ import annotations

import unittest
from typing import cast

from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
    default_study_target_defaults,
)


def _defaults(language_pack_id: str) -> LanguageProfileDefaults:
    return LanguageProfileDefaults(
        language_pack_id=language_pack_id,
        card_template_id=f"{language_pack_id}-template",
        source_language="en",
        target_language="zh" if language_pack_id == "chinese" else "ja",
        deck_name=f"{language_pack_id.title()} Deck",
        model_name=f"{language_pack_id.title()} Model",
        display_name=language_pack_id.title(),
    )


class StudyTargetDefaultsTests(unittest.TestCase):
    """Keep language selection at the injected configuration boundary."""

    def test_catalog_defensively_freezes_its_input_mapping(self) -> None:
        chinese = _defaults("chinese")
        configured = {"chinese": chinese}
        defaults = StudyTargetDefaults(configured)

        configured.clear()

        self.assertIs(defaults.for_language("chinese"), chinese)
        with self.assertRaises(TypeError):
            cast(dict[str, LanguageProfileDefaults], defaults.by_language_pack_id)[
                "japanese"
            ] = _defaults("japanese")

    def test_default_catalog_contains_supported_language_profiles(self) -> None:
        defaults = default_study_target_defaults()

        self.assertEqual(
            tuple(defaults.by_language_pack_id),
            ("chinese", "japanese"),
        )
        self.assertEqual(
            defaults.for_language("chinese").model_name,
            "Chinese JSON Vocab+++",
        )
        self.assertEqual(
            defaults.for_language("japanese").target_language,
            "ja",
        )

    def test_lookup_normalizes_the_requested_language_pack(self) -> None:
        chinese = _defaults("chinese")
        defaults = StudyTargetDefaults({"chinese": chinese})

        self.assertIs(defaults.for_language("  CHINESE  "), chinese)

    def test_unknown_language_reports_the_configured_choices(self) -> None:
        defaults = StudyTargetDefaults(
            {
                "japanese": _defaults("japanese"),
                "chinese": _defaults("chinese"),
            }
        )

        with self.assertRaisesRegex(
            ValueError,
            "unknown language pack 'klingon'; expected one of: chinese, japanese",
        ):
            defaults.for_language(" Klingon ")


if __name__ == "__main__":
    unittest.main()
