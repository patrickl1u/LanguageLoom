"""Tests for stable physical Anki profile names."""

from __future__ import annotations

import unittest

from anki_builder_app.users.profile_names import (
    IDLE_ANKI_PROFILE_NAME,
    anki_profile_name_for_discord_user,
)


class AnkiProfileNameTests(unittest.TestCase):
    def test_names_are_stable_for_idle_and_discord_profiles(self) -> None:
        self.assertEqual(IDLE_ANKI_PROFILE_NAME, "AnkiBuilderIdle")
        self.assertEqual(
            anki_profile_name_for_discord_user(123),
            "AnkiBuilderUser-123",
        )


if __name__ == "__main__":
    unittest.main()
