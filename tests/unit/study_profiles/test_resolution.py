"""Tests for study-profile request resolution."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import (
    DEFAULT_STUDY_PROFILE_ID,
    StudyProfile,
    StudyProfileContext,
)
from anki_builder_app.study_profiles.resolution import StudyProfileResolver
from tests.helpers.canonical_users import canonical_user_adapters


class StudyProfileResolverTests(unittest.TestCase):
    def test_prefers_explicit_profile_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="target",
                    display_name="Target",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Target",
                    model_name="Chinese Model",
                )
            )
            resolver = StudyProfileResolver(repository, default_study_profile(_config()))

            profile = resolver.resolve(
                StudyProfileContext(profile_id="target", user_id=999)
            )

        self.assertEqual(profile.profile_id, "target")
        self.assertEqual(profile.deck_name, "Chinese::Target")

    def test_prefers_most_specific_scoped_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="guild-default",
                    display_name="Guild Default",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Guild",
                    model_name="Chinese Model",
                    guild_id=44,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="channel-profile",
                    display_name="Channel Profile",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Channel",
                    model_name="Chinese Model",
                    guild_id=44,
                    channel_id=55,
                )
            )
            resolver = StudyProfileResolver(repository, default_study_profile(_config()))

            profile = resolver.resolve(
                StudyProfileContext(user_id=1, guild_id=44, channel_id=55)
            )

        self.assertEqual(profile.profile_id, "channel-profile")

    def test_prefers_selected_user_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="selected",
                    display_name="Selected",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Selected",
                    model_name="Chinese Model",
                )
            )
            repository.select_profile_for_user(123, "selected")
            resolver = StudyProfileResolver(repository, default_study_profile(_config()))

            profile = resolver.resolve(StudyProfileContext(user_id=123))

        self.assertEqual(profile.profile_id, "selected")
        self.assertEqual(profile.deck_name, "Chinese::Selected")

    def test_rejects_explicit_profile_outside_request_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other-user",
                    display_name="Other User",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Other",
                    model_name="Chinese Model",
                    owner_user_id=999,
                )
            )
            resolver = StudyProfileResolver(repository, default_study_profile(_config()))

            with self.assertRaisesRegex(PermissionError, "not available"):
                resolver.resolve(
                    StudyProfileContext(profile_id="other-user", user_id=123)
                )

    def test_falls_back_to_configured_default_when_no_profile_matches(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            resolver = StudyProfileResolver(
                repository,
                default_study_profile(_config(anki_deck_name="Chinese::Fallback")),
            )

            profile = resolver.resolve(StudyProfileContext(user_id=999))

        self.assertEqual(profile.profile_id, DEFAULT_STUDY_PROFILE_ID)
        self.assertEqual(profile.deck_name, "Chinese::Fallback")

    def test_accepts_explicit_configured_default_profile_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            resolver = StudyProfileResolver(
                repository,
                default_study_profile(_config(anki_deck_name="Chinese::Fallback")),
            )

            profile = resolver.resolve(
                StudyProfileContext(
                    profile_id=DEFAULT_STUDY_PROFILE_ID,
                    user_id=999,
                )
            )
            stored_profile = repository.profile_by_id(DEFAULT_STUDY_PROFILE_ID)

        self.assertEqual(profile.profile_id, DEFAULT_STUDY_PROFILE_ID)
        self.assertEqual(profile.deck_name, "Chinese::Fallback")
        self.assertIsNone(stored_profile)


def _config(*, anki_deck_name: str = "Chinese::Default") -> SimpleNamespace:
    return SimpleNamespace(
        anki_deck_name=anki_deck_name,
        anki_model_name="Chinese JSON Vocab+++",
        anki_runtime_id="primary",
        anki_lookup_deck_name="Chinese::Default",
    )


if __name__ == "__main__":
    unittest.main()
