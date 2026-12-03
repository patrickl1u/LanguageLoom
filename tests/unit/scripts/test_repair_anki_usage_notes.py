"""Tests for explicit Wiktionary dependencies in usage-note repair."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from scripts import repair_anki_usage_notes


class RepairAnkiUsageNotesTests(unittest.TestCase):
    def test_repair_candidates_use_injected_wiktionary_source(self) -> None:
        source = Mock()
        source.fetch_usage_notes.return_value = "new note"
        rows = [
            {
                "noteId": 7,
                "fields": {
                    "Traditional": {"value": "term"},
                    "Simplified": {"value": ""},
                    "Notes": {"value": "old note"},
                },
            }
        ]

        candidates = repair_anki_usage_notes._repair_candidates(rows, source)

        self.assertEqual(
            candidates,
            [{"note_id": 7, "term": "term", "old_notes": "old note", "new_notes": "new note"}],
        )
        source.fetch_usage_notes.assert_called_once_with("term")


if __name__ == "__main__":
    unittest.main()
