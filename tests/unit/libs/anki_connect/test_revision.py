"""Tests for deterministic Anki note revisions."""

from __future__ import annotations

import unittest

from anki_builder_app.libs.anki_connect.revision import note_revision_from_info


class NoteRevisionTests(unittest.TestCase):
    def test_revision_is_stable_across_mapping_and_collection_order(self) -> None:
        first = {
            "noteId": 42,
            "modelName": "Model",
            "fields": {
                "Expression": {"value": "term", "order": 0},
                "Meaning": {"value": "meaning", "order": 1},
            },
            "tags": ["second", "first"],
            "cards": [102, 101],
        }
        second = {
            "cards": [101, 102],
            "tags": ["first", "second"],
            "fields": {
                "Meaning": {"order": 1, "value": "meaning"},
                "Expression": {"order": 0, "value": "term"},
            },
            "modelName": "Model",
            "noteId": 42,
        }

        self.assertEqual(
            note_revision_from_info(first),
            note_revision_from_info(second),
        )

    def test_revision_changes_with_user_editable_content(self) -> None:
        original = {
            "noteId": 42,
            "modelName": "Model",
            "fields": {"Meaning": {"value": "first"}},
            "tags": [],
            "cards": [101],
        }
        changed = {
            **original,
            "fields": {"Meaning": {"value": "second"}},
        }

        self.assertNotEqual(
            note_revision_from_info(original),
            note_revision_from_info(changed),
        )

    def test_revision_rejects_invalid_note_identity(self) -> None:
        with self.assertRaisesRegex(ValueError, "valid noteId"):
            note_revision_from_info({"fields": {}})


if __name__ == "__main__":
    unittest.main()
