"""Tests for study-profile domain models."""

from __future__ import annotations

import unittest

from anki_builder_app.study_profiles.models import StudyProfile


class StudyProfileModelTests(unittest.TestCase):
    def test_lookup_deck_defaults_to_write_deck(self) -> None:
        profile = StudyProfile(
            profile_id="custom",
            display_name="Custom",
            anki_runtime_id="primary",
            deck_name="Chinese::Custom",
            model_name="Chinese Model",
        )

        self.assertEqual(profile.resolved_lookup_deck_name, "Chinese::Custom")

    def test_explicit_lookup_deck_can_be_broader_than_write_deck(self) -> None:
        profile = StudyProfile(
            profile_id="custom",
            display_name="Custom",
            anki_runtime_id="primary",
            deck_name="Chinese::Custom",
            lookup_deck_name="Chinese",
            model_name="Chinese Model",
        )

        self.assertEqual(profile.resolved_lookup_deck_name, "Chinese")


if __name__ == "__main__":
    unittest.main()
