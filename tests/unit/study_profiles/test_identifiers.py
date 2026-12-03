"""Tests for browser-managed study-profile identifiers."""

from __future__ import annotations

import unittest

from anki_builder_app.study_profiles.identifiers import (
    build_profile_id,
    default_language_profile_id,
    remap_imported_profile_id,
    slug_identifier,
)


class ProfileIdentifierTests(unittest.TestCase):
    def test_profile_ids_are_stable_and_sanitized(self) -> None:
        self.assertEqual(slug_identifier(" My Profile! "), "my-profile")
        self.assertEqual(build_profile_id(7, "My Profile", "Deck"), "web-7-my-profile")
        self.assertEqual(build_profile_id(7, "", "***"), "web-7-profile")
        self.assertEqual(
            default_language_profile_id(7, "Japanese Vocab"),
            "web-7-japanese-vocab",
        )

    def test_import_retains_same_owner_id_and_remaps_foreign_ids(self) -> None:
        self.assertEqual(
            remap_imported_profile_id(
                user_id=7,
                source_user_id=7,
                source_profile_id="custom-id",
                language_pack_id="japanese",
            ),
            "custom-id",
        )
        self.assertEqual(
            remap_imported_profile_id(
                user_id=8,
                source_user_id=7,
                source_profile_id="web-7-japanese",
                language_pack_id="japanese",
            ),
            "web-8-japanese",
        )
        self.assertEqual(
            remap_imported_profile_id(
                user_id=8,
                source_user_id=7,
                source_profile_id="Custom Profile",
                language_pack_id="japanese",
            ),
            "web-8-custom-profile",
        )


if __name__ == "__main__":
    unittest.main()
