"""Tests for read-only Anki duplicate detection."""

from __future__ import annotations

import unittest

from anki_builder_app.tools.duplicate_notes import (
    find_duplicate_groups,
    format_duplicate_report,
    notes_from_anki_info,
    progress_from_cards_info,
)


class DuplicateNotesTests(unittest.TestCase):
    """Verify duplicate notes are grouped by exact and likely duplicate keys."""

    def test_detects_same_note_key_and_identity(self) -> None:
        notes = notes_from_anki_info(
            [
                _row(1, "務實|务实|Adj|wù shí", "務實", "务实", "Adj", "wù shí"),
                _row(2, "務實|务实|Adj|wù shí", "務實", "务实", "Adj", "wù shí"),
            ]
        )

        groups = find_duplicate_groups(notes)

        self.assertTrue(any(group.reason == "same NoteKey" for group in groups))
        self.assertTrue(any(group.reason == "same word + POS + pinyin" for group in groups))

    def test_detects_alt_form_overlap(self) -> None:
        notes = notes_from_anki_info(
            [
                _row(1, "假使|假使|Conj|jiǎ shǐ", "假使", "假使", "Conj", "jiǎ shǐ", alt_forms="恰須"),
                _row(2, "恰須|恰须|Conj|qià xū", "恰須", "恰须", "Conj", "qià xū"),
            ]
        )

        groups = find_duplicate_groups(notes, include_word_overlap=True)

        self.assertTrue(any(group.reason == "shared Traditional/Simplified/AltForms" for group in groups))

    def test_report_handles_no_duplicates(self) -> None:
        notes = notes_from_anki_info([
            _row(1, "一代|一代|Noun|yī dài", "一代", "一代", "Noun", "yī dài"),
        ])

        report = format_duplicate_report(find_duplicate_groups(notes))

        self.assertEqual(report, "No duplicate candidates found.")

    def test_report_includes_card_progress_when_available(self) -> None:
        notes = notes_from_anki_info(
            [
                _row(1, "務實|务实|Adj|wù shí", "務實", "务实", "Adj", "wù shí"),
                _row(2, "務實|务实|Adj|wù shí", "務實", "务实", "Adj", "wù shí"),
            ]
        )
        progress = progress_from_cards_info(
            [
                {"cardId": 10, "queue": 2, "type": 2, "due": 7, "interval": 14, "factor": 2500, "reps": 12, "lapses": 1},
                {"cardId": 20, "queue": 0, "type": 0, "due": 9, "interval": 0, "factor": 0, "reps": 0, "lapses": 0},
            ]
        )

        report = format_duplicate_report(find_duplicate_groups(notes), progress)

        self.assertIn("reps=12", report)
        self.assertIn("ivl=14", report)


def _row(
    note_id: int,
    note_key: str,
    traditional: str,
    simplified: str,
    pos: str,
    pinyin: str,
    alt_forms: str = "",
) -> dict:
    return {
        "noteId": note_id,
        "cards": [note_id * 10],
        "tags": [],
        "fields": {
            "NoteKey": {"value": note_key},
            "Traditional": {"value": traditional},
            "Simplified": {"value": simplified},
            "POS": {"value": pos},
            "Pinyin": {"value": pinyin},
            "Definition": {"value": "definition"},
            "AltForms": {"value": alt_forms},
        },
    }


if __name__ == "__main__":
    unittest.main()
