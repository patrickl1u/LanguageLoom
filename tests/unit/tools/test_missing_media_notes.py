"""Tests for read-only Anki missing-media detection."""

from __future__ import annotations

import unittest

from anki_builder_app.tools.missing_media_notes import (
    active_notes,
    find_missing_media_notes,
    format_missing_media_report,
    media_notes_from_anki_info,
    progress_from_cards_info,
)


class MissingMediaNotesTests(unittest.TestCase):
    """Verify missing audio fields are detected without Anki side effects."""

    def test_detects_missing_sentence_audio(self) -> None:
        notes = media_notes_from_anki_info([
            _row(1, audio="[sound:word.mp3]", sentence_audio=""),
        ])

        missing = find_missing_media_notes(notes, mode="sentence-audio")

        self.assertEqual([note.note_id for note in missing], [1])

    def test_detects_missing_word_audio(self) -> None:
        notes = media_notes_from_anki_info([
            _row(1, audio="", sentence_audio="[sound:sentence.mp3]"),
        ])

        missing = find_missing_media_notes(notes, mode="audio")

        self.assertEqual([note.note_id for note in missing], [1])

    def test_active_notes_excludes_suspended_cards(self) -> None:
        notes = media_notes_from_anki_info([
            _row(1, audio="", sentence_audio=""),
            _row(2, audio="", sentence_audio=""),
        ])
        progress = progress_from_cards_info([
            {"cardId": 10, "queue": -1, "type": 0, "due": 0, "interval": 0, "reps": 0, "lapses": 0},
            {"cardId": 20, "queue": 0, "type": 0, "due": 0, "interval": 0, "reps": 0, "lapses": 0},
        ])

        active = active_notes(notes, progress)

        self.assertEqual([note.note_id for note in active], [2])

    def test_report_handles_no_missing_media(self) -> None:
        notes = media_notes_from_anki_info([
            _row(1, audio="[sound:word.mp3]", sentence_audio="[sound:sentence.mp3]"),
        ])

        report = format_missing_media_report(find_missing_media_notes(notes))

        self.assertEqual(report, "No missing-media notes found.")

    def test_report_includes_missing_labels(self) -> None:
        notes = media_notes_from_anki_info([
            _row(1, audio="", sentence_audio=""),
        ])

        report = format_missing_media_report(find_missing_media_notes(notes))

        self.assertIn("missing=Audio,SentenceAudio", report)
        self.assertIn("word=袁世凱", report)


def _row(note_id: int, audio: str, sentence_audio: str) -> dict:
    return {
        "noteId": note_id,
        "cards": [note_id * 10],
        "tags": [],
        "fields": {
            "Traditional": {"value": "袁世凱"},
            "Simplified": {"value": "袁世凯"},
            "POS": {"value": "Noun"},
            "Pinyin": {"value": "yuánshìkǎi"},
            "Example": {"value": "袁世凱是中國近代史上的重要人物。"},
            "Audio": {"value": audio},
            "SentenceAudio": {"value": sentence_audio},
        },
    }


if __name__ == "__main__":
    unittest.main()
