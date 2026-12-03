"""Tests for profile-scoped note lookup operations."""

from __future__ import annotations

import unittest

from anki_builder_app.deck_content.templates import CardTemplate, EditStateFieldMap
from anki_builder_app.deck_content.workflows.note_lookup import (
    EditLookupWorkflow,
    find_notes_by_ids,
    find_notes_by_lookup_term,
    note_states_from_info,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info


TEST_TEMPLATE = CardTemplate(
    template_id="test-template",
    required_fields=("Key", "Expression", "Aliases"),
    note_key_field="Key",
    lookup_fields=("Expression", "Aliases"),
    edit_state_fields=EditStateFieldMap(primary="Expression"),
    multi_value_lookup_fields=("Aliases",),
    multi_value_separator="|",
)


class NoteLookupTests(unittest.TestCase):
    def test_returns_empty_without_matching_note_ids(self) -> None:
        repository = _FakeLookupRepository(note_ids={})

        states = find_notes_by_lookup_term(
            "missing",
            repository=repository,
            card_template=TEST_TEMPLATE,
            language_pack=_FakeLanguagePack(("missing",)),
        )

        self.assertEqual(states, [])
        self.assertEqual(repository.notes_info_calls, [])

    def test_deduplicates_note_ids_and_filters_rows_by_template_lookup_fields(self) -> None:
        repository = _FakeLookupRepository(
            note_ids={
                ("Expression", "query"): [1, 2],
                ("Aliases", "query"): [2, 3],
                ("Aliases", "alias&decoded"): [3],
            },
            rows=[
                _note_row(1, expression="query"),
                _note_row(2, expression="not-a-match"),
                _note_row(3, expression="other", aliases="first|alias&amp;decoded"),
            ],
        )

        states = find_notes_by_lookup_term(
            "input",
            repository=repository,
            card_template=TEST_TEMPLATE,
            language_pack=_FakeLanguagePack(("query", "alias&decoded")),
        )

        self.assertEqual([state.note_id for state in states], [1, 3])
        self.assertEqual([state.profile_id for state in states], ["lookup-profile"] * 2)
        self.assertEqual(repository.notes_info_calls, [(1, 2, 3)])

    def test_workflow_delegates_to_profile_scoped_lookup(self) -> None:
        repository = _FakeLookupRepository(
            note_ids={("Expression", "query"): [1]},
            rows=[_note_row(1, expression="query")],
        )
        workflow = EditLookupWorkflow(
            profile=repository.profile,
            repository=repository,
            card_template=TEST_TEMPLATE,
            language_pack=_FakeLanguagePack(("query",)),
        )

        states = workflow.find_notes_by_lookup_term("input")

        self.assertEqual([state.note_id for state in states], [1])

    def test_exact_note_lookup_deduplicates_and_preserves_requested_order(self) -> None:
        repository = _FakeLookupRepository(
            note_ids={},
            rows=[
                _note_row(1, expression="one"),
                _note_row(2, expression="two"),
                _note_row(3, expression="three"),
            ],
        )

        states = find_notes_by_ids(
            (3, 1, 3, 0, -1, 2),
            repository=repository,
            card_template=TEST_TEMPLATE,
        )

        self.assertEqual([state.note_id for state in states], [3, 1, 2])
        self.assertEqual([state.profile_id for state in states], ["lookup-profile"] * 3)
        self.assertEqual(repository.notes_info_calls, [(3, 1, 2)])

    def test_workflow_exact_note_lookup_returns_only_existing_receipt_notes(self) -> None:
        repository = _FakeLookupRepository(
            note_ids={},
            rows=[_note_row(4, expression="four")],
        )
        workflow = EditLookupWorkflow(
            profile=repository.profile,
            repository=repository,
            card_template=TEST_TEMPLATE,
            language_pack=_FakeLanguagePack(()),
        )

        states = workflow.find_notes_by_ids((5, 4))

        self.assertEqual([state.note_id for state in states], [4])
        self.assertEqual(repository.notes_info_calls, [(5, 4)])

    def test_note_state_projection_skips_invalid_ids_and_normalizes_scalar_fields(self) -> None:
        rows = [
                {"noteId": "invalid", "fields": {}},
                {
                    "noteId": 4,
                    "fields": {
                        "Key": {"value": "key-4"},
                        "Expression": 42,
                        "Aliases": {"value": ""},
                    },
                },
            ]
        states = note_states_from_info(
            rows,
            TEST_TEMPLATE,
            profile_id="profile-4",
        )

        self.assertEqual(len(states), 1)
        self.assertEqual(states[0].note_id, 4)
        self.assertEqual(states[0].fields["Expression"], "42")
        self.assertEqual(states[0].profile_id, "profile-4")
        self.assertEqual(states[0].revision, note_revision_from_info(rows[1]))


class _FakeLanguagePack:
    def __init__(self, lookup_terms: tuple[str, ...]) -> None:
        self._lookup_terms = lookup_terms

    def lookup_terms(self, word: str) -> list[str]:
        del word
        return list(self._lookup_terms)


class _FakeLookupRepository:
    def __init__(
        self,
        *,
        note_ids: dict[tuple[str, str], list[int]],
        rows: list[dict] | None = None,
    ) -> None:
        self.profile = StudyProfile(
            profile_id="lookup-profile",
            display_name="Lookup",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        self._note_ids = note_ids
        self._rows = rows or []
        self.notes_info_calls: list[tuple[int, ...]] = []

    def find_note_ids_by_model_field(self, field_name: str, value: str) -> list[int]:
        return list(self._note_ids.get((field_name, value), ()))

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.notes_info_calls.append(tuple(note_ids))
        return [row for row in self._rows if row.get("noteId") in note_ids]


def _note_row(
    note_id: int,
    *,
    expression: str,
    aliases: str = "",
) -> dict:
    return {
        "noteId": note_id,
        "fields": {
            "Key": {"value": f"key-{note_id}"},
            "Expression": {"value": expression},
            "Aliases": {"value": aliases},
        },
    }


if __name__ == "__main__":
    unittest.main()
