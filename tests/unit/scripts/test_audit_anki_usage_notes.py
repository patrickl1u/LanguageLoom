"""Tests for explicit Wiktionary dependencies in usage-note audits."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from scripts import audit_anki_usage_notes


class AuditAnkiUsageNotesTests(unittest.TestCase):
    def test_refetch_uses_injected_source_and_records_differences(self) -> None:
        source = Mock()
        source.fetch_usage_notes.return_value = "new note"
        row = audit_anki_usage_notes.UsageNoteAuditRow(
            note_id=7,
            traditional="term",
            simplified="",
            notes="old note",
            issues=[],
        )

        audit_anki_usage_notes._refetch_usage_notes([row], source)

        self.assertEqual(row.refetched_notes, "new note")
        self.assertEqual(row.issues, ["refetch differs"])
        source.fetch_usage_notes.assert_called_once_with("term")


if __name__ == "__main__":
    unittest.main()
