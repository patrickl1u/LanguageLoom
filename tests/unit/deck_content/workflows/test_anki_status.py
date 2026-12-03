"""Tests for the interface-neutral Anki status operation."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.deck_content.workflows.anki_status import AnkiStatusWorkflow
from anki_builder_app.study_profiles.models import StudyProfile


class AnkiStatusWorkflowTests(unittest.TestCase):
    def test_check_status_verifies_repository_and_formats_profile(self) -> None:
        profile = StudyProfile(
            profile_id="profile-a",
            display_name="Profile A",
            anki_runtime_id="primary",
            deck_name="Write Deck",
            lookup_deck_name="Lookup Deck",
            model_name="Model A",
        )
        repository = Mock()
        repository.version.return_value = 5

        message = AnkiStatusWorkflow(profile, repository).check_status()

        repository.ensure_ready.assert_called_once_with()
        repository.version.assert_called_once_with()
        self.assertEqual(
            message,
            "AnkiConnect: ok (v5)\n"
            "Profile: Profile A (profile-a)\n"
            "Write deck: Write Deck\n"
            "Lookup deck: Lookup Deck\n"
            "Model: Model A",
        )


if __name__ == "__main__":
    unittest.main()
