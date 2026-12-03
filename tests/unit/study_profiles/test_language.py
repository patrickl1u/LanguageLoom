"""Tests for study-profile language resolution."""

from __future__ import annotations

import unittest

from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import StudyProfile


class StudyProfileLanguageTests(unittest.TestCase):
    def test_prefers_canonical_target_language(self) -> None:
        profile = StudyProfile(
            profile_id="custom",
            display_name="Custom",
            anki_runtime_id="primary",
            deck_name="Custom",
            model_name="Custom",
            target_language="japanese",
            language_pack_id="chinese",
        )

        self.assertEqual(effective_profile_language(profile), "ja")

    def test_falls_back_to_pack_for_stale_metadata(self) -> None:
        profile = StudyProfile(
            profile_id="stale-ja",
            display_name="Stale Japanese",
            anki_runtime_id="primary",
            deck_name="Japanese::Deck",
            model_name="Japanese JSON Vocab",
            target_language="",
            language_pack_id="japanese",
        )

        self.assertEqual(effective_profile_language(profile), "ja")

    def test_preserves_unknown_explicit_target(self) -> None:
        profile = StudyProfile(
            profile_id="fake",
            display_name="Fake",
            anki_runtime_id="primary",
            deck_name="Fake",
            model_name="Fake",
            target_language="xx",
            language_pack_id="fake-language",
        )

        self.assertEqual(effective_profile_language(profile), "xx")


if __name__ == "__main__":
    unittest.main()
