"""Tests for the practice Anki card repository."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.practice.infrastructure.anki.repository import (
    PracticeAnkiCardRepository,
    _fields_from_notes_info_row,
    _int_field,
    _note_id_from_card_info,
    _progress_from_card_info,
    _split_clean_alt_forms,
    _strip_html,
)


class PracticeAnkiCardRepositoryTests(unittest.TestCase):
    def test_find_cards_queries_all_fields_and_filters_returned_notes(self) -> None:
        client = FakeClient(
            find_notes={
                "Traditional": [1],
                "Simplified": [1, 2],
                "AltForms": [3],
            },
            notes=[
                _note(1, traditional="target", simplified="target"),
                _note(2, traditional="other", simplified="other"),
                _note(3, traditional="third", simplified="third", alt_forms="target  /  alias&amp;"),
                {"noteId": "invalid", "fields": {}},
            ],
        )
        repository = _repository(client)

        with patch(
            "anki_builder_app.practice.infrastructure.anki.repository.lookup_variants",
            return_value=["target"],
        ):
            cards = repository.find_cards("target")

        self.assertEqual([card.note_id for card in cards], [1, 3])
        self.assertEqual(cards[1].alt_forms, ("target", "alias&"))
        find_queries = [params["query"] for action, params in client.calls if action == "findNotes"]
        self.assertEqual(len(find_queries), 3)
        self.assertTrue(all('note:"Model Name"' in query for query in find_queries))
        self.assertEqual(repository.find_one("missing"), None)

    def test_find_cards_returns_empty_without_matching_note_ids(self) -> None:
        client = FakeClient()
        repository = _repository(client)

        with patch(
            "anki_builder_app.practice.infrastructure.anki.repository.lookup_variants",
            return_value=["missing"],
        ):
            self.assertEqual(repository.find_cards("missing"), [])

        self.assertFalse(any(action == "notesInfo" for action, _ in client.calls))

    def test_due_and_missed_queries_are_scoped_and_counts_are_exact(self) -> None:
        client = FakeClient(
            find_cards={
                "is:due": [11, 12, 13],
                "rated:2:1": [21, 22],
            },
            cards=[_card_info(11, 1), _card_info(12, 2), _card_info(13, 3)],
            notes=[_note(1), _note(2), _note(3)],
        )
        repository = _repository(client)

        due = repository.get_due_cards(limit=2)
        due_count = repository.count_due_cards()
        missed_count = repository.count_missed_cards(days=2)

        self.assertEqual([card.note_id for card, _ in due], [1, 2])
        self.assertEqual(due_count, 3)
        self.assertEqual(missed_count, 2)
        queries = [params["query"] for action, params in client.calls if action == "findCards"]
        self.assertTrue(all('deck:"Deck Name" note:"Model Name"' in query for query in queries))

    def test_weak_cards_deduplicate_queries_and_mark_failure_windows(self) -> None:
        client = FakeClient(
            find_cards={
                "rated:1:1": [11],
                "rated:7:1": [11, 12],
                "is:due": [12],
                "prop:lapses>0": [13],
                "tag:leech": [13],
            },
            cards=[
                _card_info(11, 1, lapses=1),
                _card_info(12, 2, lapses=2),
                _card_info(13, 3, lapses=3),
            ],
            notes=[_note(1), _note(2), _note(3)],
        )
        repository = _repository(client)

        rows = repository.get_candidate_weak_cards(limit=2)

        self.assertEqual([card.note_id for card, _ in rows], [1, 2])
        first_progress = rows[0][1][0]
        second_progress = rows[1][1][0]
        self.assertTrue(first_progress.failed_today)
        self.assertTrue(first_progress.failed_recently)
        self.assertFalse(second_progress.failed_today)
        self.assertTrue(second_progress.failed_recently)

    def test_progress_projection_skips_malformed_rows_and_accepts_alias_keys(self) -> None:
        self.assertIsNone(_progress_from_card_info({}, set(), set()))
        progress = _progress_from_card_info(
            {"card_id": 7, "noteId": 8, "queue": "bad", "reps": 3},
            {7},
            set(),
        )

        self.assertIsNotNone(progress)
        assert progress is not None
        self.assertEqual((progress.card_id, progress.note_id, progress.queue, progress.reps), (7, 8, 0, 3))
        self.assertTrue(progress.failed_today)
        self.assertEqual(_note_id_from_card_info({"note": 0, "noteId": 9}), 9)
        self.assertEqual(_int_field({"value": True}, "value"), True)

    def test_field_and_text_helpers_normalize_anki_shapes(self) -> None:
        self.assertEqual(
            _fields_from_notes_info_row({"fields": {"A": {"value": "x"}, "B": 2}}),
            {"A": "x", "B": "2"},
        )
        self.assertEqual(_split_clean_alt_forms(" one  /  two&amp; "), ["one", "two&"])
        self.assertEqual(_strip_html(" one<br>two &amp; <b>three</b> "), "one\ntwo & three")

    def test_script_lookup_falls_back_when_conversion_is_unavailable(self) -> None:
        with patch(
            "anki_builder_app.practice.infrastructure.anki.repository.lookup_variants",
            side_effect=RuntimeError("unavailable"),
        ):
            self.assertEqual(PracticeAnkiCardRepository._script_lookup_terms("target"), ["target"])


class FakeClient:
    def __init__(
        self,
        *,
        find_notes: dict[str, list[int]] | None = None,
        find_cards: dict[str, list[int]] | None = None,
        notes: list[dict] | None = None,
        cards: list[dict] | None = None,
    ) -> None:
        self.find_notes = find_notes or {}
        self.find_cards = find_cards or {}
        self.notes = notes or []
        self.cards = cards or []
        self.calls: list[tuple[str, dict]] = []

    def invoke(self, action: str, params: dict):
        self.calls.append((action, params))
        if action == "findNotes":
            query = params["query"]
            return next((ids for field, ids in self.find_notes.items() if f"{field}:" in query), [])
        if action == "findCards":
            query = params["query"]
            return next((ids for suffix, ids in self.find_cards.items() if query.endswith(suffix)), [])
        if action == "notesInfo":
            wanted = set(params["notes"])
            return [row for row in self.notes if row.get("noteId") in wanted]
        if action == "cardsInfo":
            wanted = set(params["cards"])
            return [row for row in self.cards if (row.get("cardId") or row.get("card_id")) in wanted]
        raise AssertionError(f"unexpected Anki action: {action}")


def _repository(client: FakeClient) -> PracticeAnkiCardRepository:
    return PracticeAnkiCardRepository(client, "Model Name", "Deck Name")


def _note(
    note_id: int,
    *,
    traditional: str = "target",
    simplified: str = "target",
    alt_forms: str = "",
) -> dict:
    values = {
        "NoteKey": str(note_id),
        "Traditional": traditional,
        "Simplified": simplified,
        "POS": "noun",
        "Pinyin": "pin1 yin1",
        "Definition": "<b>definition</b>",
        "ExampleFrag": f"Use {simplified} here.",
        "AltForms": alt_forms,
    }
    return {"noteId": note_id, "fields": {key: {"value": value} for key, value in values.items()}}


def _card_info(card_id: int, note_id: int, *, lapses: int = 0) -> dict:
    return {
        "cardId": card_id,
        "note": note_id,
        "queue": 2,
        "type": 2,
        "due": 1,
        "interval": 2,
        "factor": 2500,
        "reps": 3,
        "lapses": lapses,
    }


if __name__ == "__main__":
    unittest.main()
