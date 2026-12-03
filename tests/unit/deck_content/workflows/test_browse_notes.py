"""Tests for target-aware note browsing."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.templates import CardTemplate, EditStateFieldMap
from anki_builder_app.deck_content.workflows.browse_notes import (
    MAX_SEARCH_LENGTH,
    BrowseNoteSort,
    BrowseNotesQuery,
    BrowseNotesWorkflow,
)


TEST_TEMPLATE = CardTemplate(
    template_id="browse-test",
    required_fields=("Key", "Expression", "Meaning", "Sample"),
    note_key_field="Key",
    lookup_fields=("Expression",),
    edit_state_fields=EditStateFieldMap(primary="Expression"),
    definition_field="Meaning",
    example_field="Sample",
    word_audio_field="Audio",
)


class BrowseNotesWorkflowTests(unittest.TestCase):
    def test_id_sort_paginates_before_loading_note_details(self) -> None:
        repository = _Repository(
            note_ids=list(range(1, 31)),
            rows=[_row(note_id, f"Term {note_id}") for note_id in range(1, 31)],
        )
        workflow = _workflow(repository)

        newest = workflow.browse(
            " Deck ",
            BrowseNotesQuery(sort=BrowseNoteSort.NEWEST, page=2, page_size=10),
        )
        oldest = workflow.browse(
            "Deck",
            BrowseNotesQuery(sort=BrowseNoteSort.OLDEST, page=1, page_size=10),
        )

        self.assertEqual([note.note_id for note in newest.items], list(range(20, 10, -1)))
        self.assertEqual([note.note_id for note in oldest.items], list(range(1, 11)))
        self.assertEqual(repository.find_calls, ["Deck", "Deck"])
        self.assertEqual(repository.info_calls[0], tuple(range(20, 10, -1)))
        self.assertEqual(repository.info_calls[1], tuple(range(1, 11)))
        self.assertEqual(newest.total_items, 30)
        self.assertEqual(newest.total_pages, 3)
        self.assertEqual((newest.first_item, newest.last_item), (11, 20))
        self.assertTrue(newest.has_previous)
        self.assertTrue(newest.has_next)

    def test_filter_and_label_sorts_use_plain_template_values(self) -> None:
        repository = _Repository(
            note_ids=[1, 2, 3, 4],
            rows=[
                _row(1, "Zebra", meaning="last"),
                _row(2, "<b>apple</b>", meaning="A fruit"),
                _row(3, "Apple", sample="FRUIT sample"),
                _row(4, "Banana", meaning="yellow"),
            ],
        )
        workflow = _workflow(repository)

        ascending = workflow.browse(
            "Deck",
            BrowseNotesQuery(sort=BrowseNoteSort.LABEL_ASC, page_size=10),
        )
        descending = workflow.browse(
            "Deck",
            BrowseNotesQuery(sort=BrowseNoteSort.LABEL_DESC, page_size=10),
        )
        filtered = workflow.browse(
            "Deck",
            BrowseNotesQuery(search=" fruit ", sort=BrowseNoteSort.NEWEST, page_size=10),
        )
        by_id = workflow.browse(
            "Deck",
            BrowseNotesQuery(search="4", sort=BrowseNoteSort.OLDEST, page_size=10),
        )

        self.assertEqual([note.note_id for note in ascending.items], [3, 2, 4, 1])
        self.assertEqual([note.note_id for note in descending.items], [1, 4, 3, 2])
        self.assertEqual([note.note_id for note in filtered.items], [3, 2])
        self.assertEqual([note.note_id for note in by_id.items], [4])
        self.assertEqual(ascending.items[1].label, "apple")
        self.assertEqual(filtered.items[0].example, "FRUIT sample")

    def test_full_projection_batches_requests_and_clamps_empty_pages(self) -> None:
        note_ids = list(range(1, 252))
        repository = _Repository(
            note_ids=note_ids + [251],
            rows=[_row(note_id, f"Term {note_id}") for note_id in note_ids],
        )
        workflow = _workflow(repository)

        empty = workflow.browse(
            "Deck",
            BrowseNotesQuery(
                search="does-not-match",
                sort=BrowseNoteSort.LABEL_ASC,
                page=99,
                page_size=25,
            ),
        )

        self.assertEqual([len(call) for call in repository.info_calls], [250, 1])
        self.assertEqual(empty.items, ())
        self.assertEqual(empty.page, 1)
        self.assertEqual(empty.total_pages, 0)
        self.assertEqual((empty.first_item, empty.last_item), (0, 0))
        self.assertFalse(empty.has_previous)
        self.assertFalse(empty.has_next)

    def test_requested_page_is_clamped_to_last_populated_page(self) -> None:
        repository = _Repository(
            note_ids=list(range(1, 13)),
            rows=[_row(note_id, f"Term {note_id}") for note_id in range(1, 13)],
        )

        page = _workflow(repository).browse(
            "Deck",
            BrowseNotesQuery(page=99, page_size=10),
        )

        self.assertEqual(page.page, 2)
        self.assertEqual([note.note_id for note in page.items], [2, 1])
        self.assertEqual((page.first_item, page.last_item), (11, 12))
        self.assertTrue(page.has_previous)
        self.assertFalse(page.has_next)

    def test_filtered_batches_preserve_ties_missing_rows_and_fresh_reads(self) -> None:
        class ReversedRepository(_Repository):
            def notes_info(self, note_ids: list[int]) -> list[dict]:
                return list(reversed(super().notes_info(note_ids)))

        repository = ReversedRepository(
            note_ids=list(range(1, 502)),
            rows=[
                _row(i, "different" if i == 251 else "<b>same</b>")
                for i in range(1, 502) if i != 248
            ],
        )
        workflow = _workflow(repository)
        query = BrowseNotesQuery(search="same", sort=BrowseNoteSort.LABEL_ASC, page=11)
        page = workflow.browse("Deck", query)
        self.assertEqual(page.total_items, 499)
        self.assertEqual([note.note_id for note in page.items], [250, 249, *range(247, 224, -1)])
        self.assertEqual([len(call) for call in repository.info_calls], [250, 250, 1])
        self.assertTrue(all(note.state.profile_id == "profile" for note in page.items))
        self.assertEqual(page.items[0].state.fields["Expression"], "<b>same</b>")

        repository.rows = [_row(251, "same", meaning="fresh content")]
        refreshed = workflow.browse("Deck", query)
        self.assertEqual(refreshed.total_items, 1)
        self.assertEqual(refreshed.page, 1)
        self.assertEqual(refreshed.items[0].definition, "fresh content")
        self.assertEqual([len(call) for call in repository.info_calls], [250, 250, 1] * 2)

    def test_empty_deck_result_does_not_request_note_details(self) -> None:
        repository = _Repository()

        page = _workflow(repository).browse("Deck", BrowseNotesQuery())

        self.assertEqual(page.items, ())
        self.assertEqual(page.total_items, 0)
        self.assertEqual(repository.info_calls, [])

    def test_note_requires_exact_target_membership_and_matching_note_info(self) -> None:
        repository = _Repository(
            note_ids=[42],
            rows=[_row(42, "Owned")],
            owned_note_ids={42},
        )
        workflow = _workflow(repository)

        state = workflow.note(42, " Deck ")

        self.assertEqual(state.note_id, 42)
        self.assertEqual(state.profile_id, "profile")
        self.assertEqual(repository.ownership_calls, [(42, "Deck")])

        for note_id, deck_name in ((0, "Deck"), (42, ""), (99, "Deck")):
            with self.subTest(note_id=note_id, deck_name=deck_name):
                with self.assertRaisesRegex(LookupError, "selected deck"):
                    workflow.note(note_id, deck_name)

        repository.owned_note_ids.add(43)
        with self.assertRaisesRegex(LookupError, "selected deck"):
            workflow.note(43, "Deck")

        repository.notes_info = lambda note_ids: [_row(44, "Wrong note")]
        with self.assertRaisesRegex(LookupError, "selected deck"):
            workflow.note(43, "Deck")

    def test_query_and_deck_validation_reject_invalid_input(self) -> None:
        for kwargs, message in (
            ({"search": "x" * (MAX_SEARCH_LENGTH + 1)}, "search"),
            ({"sort": "newest"}, "sort"),
            ({"page": 0}, "page"),
            ({"page_size": 11}, "page size"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, message):
                    BrowseNotesQuery(**kwargs)

        with self.assertRaisesRegex(ValueError, "deck"):
            _workflow(_Repository()).browse(" ", BrowseNotesQuery())


class _Repository:
    def __init__(
        self,
        *,
        note_ids: list[int] | None = None,
        rows: list[dict] | None = None,
        owned_note_ids: set[int] | None = None,
    ) -> None:
        self.note_ids = note_ids or []
        self.rows = rows or []
        self.owned_note_ids = owned_note_ids or set()
        self.find_calls: list[str] = []
        self.info_calls: list[tuple[int, ...]] = []
        self.ownership_calls: list[tuple[int, str]] = []

    def find_note_ids_in_deck(self, deck_name: str) -> list[int]:
        self.find_calls.append(deck_name)
        return list(self.note_ids)

    def note_id_in_deck(self, note_id: int, deck_name: str) -> bool:
        self.ownership_calls.append((note_id, deck_name))
        return note_id in self.owned_note_ids

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.info_calls.append(tuple(note_ids))
        by_id = {row.get("noteId"): row for row in self.rows}
        return [by_id[note_id] for note_id in note_ids if note_id in by_id]


def _workflow(repository: _Repository) -> BrowseNotesWorkflow:
    return BrowseNotesWorkflow(repository, TEST_TEMPLATE, "profile")


def _row(
    note_id: int,
    expression: str,
    *,
    meaning: str = "",
    sample: str = "",
) -> dict:
    values = {
        "Key": f"key-{note_id}",
        "Expression": expression,
        "Meaning": meaning,
        "Sample": sample,
        "Audio": "",
    }
    return {
        "noteId": note_id,
        "fields": {name: {"value": value} for name, value in values.items()},
    }


if __name__ == "__main__":
    unittest.main()
