"""Tests for generated note candidate models."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.models import GeneratedNoteCandidate


class GeneratedNoteCandidateTests(unittest.TestCase):
    """Verify generic candidate labels."""

    def test_generic_candidate_uses_generic_labels(self) -> None:
        candidate = GeneratedNoteCandidate(
            term="source-term",
            note_key="note-key",
            fields={"NoteKey": "note-key"},
            tags=["tag"],
            media=[],
            display_label="Display Label",
            detail_label="Template Detail",
        )

        self.assertEqual(candidate.summary_label, "Display Label")
        self.assertEqual(candidate.summary_detail, "Template Detail")

    def test_generic_candidate_falls_back_to_term_and_unspecified_detail(self) -> None:
        candidate = GeneratedNoteCandidate(
            term="source-term",
            note_key="note-key",
            fields={"NoteKey": "note-key"},
            tags=[],
            media=[],
        )

        self.assertEqual(candidate.summary_label, "source-term")
        self.assertEqual(candidate.summary_detail, "unspecified")

    def test_candidate_summary_detail_includes_pronunciation_when_present(self) -> None:
        candidate = GeneratedNoteCandidate(
            term="source-term",
            note_key="note-key",
            fields={"NoteKey": "note-key"},
            tags=[],
            media=[],
            detail_label="Verb",
            pronunciation="ren4 tong2",
            pronunciation_label="Pinyin",
        )

        self.assertEqual(candidate.summary_detail, "Verb; Pinyin: ren4 tong2")

if __name__ == "__main__":
    unittest.main()
