"""Tests for configured study-profile defaults."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import (
    DEFAULT_CARD_TEMPLATE_ID,
    DEFAULT_LANGUAGE_PACK_ID,
    DEFAULT_STUDY_PROFILE_ID,
)


class StudyProfileDefaultTests(unittest.TestCase):
    def test_default_study_profile_uses_supplied_config(self) -> None:
        profile = default_study_profile(
            _config(
                anki_deck_name="Chinese::Custom",
                anki_lookup_deck_name="Chinese",
                anki_model_name="Chinese Custom Model",
            )
        )

        self.assertEqual(profile.profile_id, DEFAULT_STUDY_PROFILE_ID)
        self.assertEqual(profile.anki_runtime_id, "primary")
        self.assertEqual(profile.deck_name, "Chinese::Custom")
        self.assertEqual(profile.lookup_deck_name, "Chinese")
        self.assertEqual(profile.resolved_lookup_deck_name, "Chinese")
        self.assertEqual(profile.model_name, "Chinese Custom Model")
        self.assertEqual(profile.language_pack_id, DEFAULT_LANGUAGE_PACK_ID)
        self.assertEqual(profile.card_template_id, DEFAULT_CARD_TEMPLATE_ID)
        self.assertTrue(profile.is_default)


def _config(
    *,
    anki_deck_name: str = "Chinese::Default",
    anki_lookup_deck_name: str = "Chinese::Default",
    anki_model_name: str = "Chinese JSON Vocab+++",
) -> SimpleNamespace:
    return SimpleNamespace(
        anki_deck_name=anki_deck_name,
        anki_model_name=anki_model_name,
        anki_runtime_id="primary",
        anki_lookup_deck_name=anki_lookup_deck_name,
    )


if __name__ == "__main__":
    unittest.main()
