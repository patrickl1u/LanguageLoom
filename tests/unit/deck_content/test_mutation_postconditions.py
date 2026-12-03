"""Tests for content-free mutation post-sync proofs."""

from __future__ import annotations

import json
import unittest

from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostconditionFormatError,
    MutationPostconditionMismatchError,
    build_note_cards_postcondition,
    mutation_postcondition_json,
    parse_mutation_postcondition,
    verify_mutation_postcondition,
)
from anki_builder_app.study_profiles.models import StudyProfile


class MutationPostconditionTests(unittest.TestCase):
    def test_round_trip_is_canonical_and_stores_no_managed_content(self) -> None:
        condition = _condition()

        encoded = mutation_postcondition_json(condition)

        self.assertEqual(parse_mutation_postcondition(encoded), condition)
        self.assertNotIn("secret-note-key", encoded)
        self.assertNotIn("fresh definition", encoded)
        self.assertNotIn("fresh example", encoded)
        self.assertIn('"field_name":"Definition"', encoded)
        self.assertEqual(mutation_postcondition_json(condition), encoded)

    def test_verification_accepts_replacement_card_for_the_same_note(self) -> None:
        reader = _Reader(
            notes=[_note_row(card_ids=[999])],
            cards=[{"cardId": 999, "deckName": "Deck"}],
        )

        verify_mutation_postcondition(reader, _profile(), _condition())

        self.assertEqual(reader.note_requests, [[7]])
        self.assertEqual(reader.card_requests, [[999]])

    def test_verification_proves_replacement_card_suspension(self) -> None:
        reader = _Reader(
            notes=[_note_row(card_ids=[999])],
            cards=[{"cardId": 999, "deckName": "Deck"}],
            suspensions={999: True},
        )
        condition = build_note_cards_postcondition(
            _profile(),
            note_key_field="NoteKey",
            targets=(
                (
                    7,
                    "secret-note-key",
                    True,
                    {
                        "Definition": "fresh definition",
                        "Example": "fresh example",
                    },
                ),
            ),
            expected_suspension_by_note_id={7: True},
        )

        verify_mutation_postcondition(reader, _profile(), condition)

        self.assertEqual(reader.suspension_requests, [[999]])
        self.assertTrue(condition.targets[0].expected_suspended)

    def test_verification_rejects_wrong_replacement_card_suspension(self) -> None:
        reader = _Reader(
            notes=[_note_row(card_ids=[999])],
            cards=[{"cardId": 999, "deckName": "Deck"}],
            suspensions={999: True},
        )
        condition = build_note_cards_postcondition(
            _profile(),
            note_key_field="NoteKey",
            targets=((7, "secret-note-key", True, {"Definition": "fresh definition"}),),
            expected_suspension_by_note_id={7: False},
        )

        with self.assertRaisesRegex(
            MutationPostconditionMismatchError,
            "changed suspension state",
        ):
            verify_mutation_postcondition(reader, _profile(), condition)

    def test_explicit_unconstrained_deck_still_proves_card_identity(self) -> None:
        condition = build_note_cards_postcondition(
            _profile(),
            note_key_field="NoteKey",
            targets=((7, "secret-note-key", True, {"Definition": "fresh definition"}),),
            expected_deck_names={7: None},
        )
        reader = _Reader(
            notes=[_note_row()],
            cards=[{"cardId": 70, "deckName": "A valid alternate deck"}],
        )

        verify_mutation_postcondition(reader, _profile(), condition)

        self.assertIsNone(condition.targets[0].expected_deck_name)

    def test_stale_managed_definition_or_example_is_a_remote_conflict(self) -> None:
        for field_name, row in (
            ("Definition", _note_row(definition="stale definition")),
            ("Example", _note_row(example="stale example")),
        ):
            reader = _Reader(
                notes=[row],
                cards=[{"cardId": 70, "deckName": "Deck"}],
            )

            with self.subTest(field_name=field_name), self.assertRaises(
                MutationPostconditionMismatchError
            ) as raised:
                verify_mutation_postcondition(reader, _profile(), _condition())

            self.assertEqual(raised.exception.code, "remote_state_conflict")

    def test_missing_note_key_cards_and_deck_are_remote_conflicts(self) -> None:
        cases = (
            (_Reader(notes=[], cards=[]), "missing or was replaced"),
            (
                _Reader(
                    notes=[_note_row(note_key="another-key")],
                    cards=[{"cardId": 70, "deckName": "Deck"}],
                ),
                "changed identity",
            ),
            (_Reader(notes=[_note_row(card_ids=[])], cards=[]), "no generated cards"),
            (
                _Reader(
                    notes=[_note_row()],
                    cards=[{"cardId": 70, "deckName": "Wrong"}],
                ),
                "outside the target deck",
            ),
        )

        for reader, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(
                MutationPostconditionMismatchError,
                message,
            ):
                verify_mutation_postcondition(reader, _profile(), _condition())

    def test_profile_and_persisted_envelope_fail_closed(self) -> None:
        other = StudyProfile(
            profile_id="other",
            display_name="Other",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
            card_template_id="template",
        )
        with self.assertRaisesRegex(
            MutationPostconditionMismatchError,
            "study profile",
        ):
            verify_mutation_postcondition(_Reader([], []), other, _condition())

        for value in ("{}", '{"schema_version":2}', "not-json"):
            with self.subTest(value=value), self.assertRaises(
                MutationPostconditionFormatError
            ):
                parse_mutation_postcondition(value)

    def test_managed_field_envelope_rejects_missing_empty_or_malformed_data(
        self,
    ) -> None:
        encoded = mutation_postcondition_json(_condition())
        valid = json.loads(encoded)
        malformed: list[dict] = []

        missing = json.loads(encoded)
        del missing["targets"][0]["managed_fields"]
        malformed.append(missing)

        empty = json.loads(encoded)
        empty["targets"][0]["managed_fields"] = []
        malformed.append(empty)

        duplicate = json.loads(encoded)
        duplicate["targets"][0]["managed_fields"].append(
            dict(duplicate["targets"][0]["managed_fields"][0])
        )
        malformed.append(duplicate)

        raw_value = json.loads(encoded)
        raw_value["targets"][0]["managed_fields"][0]["value"] = (
            "raw content must not be accepted"
        )
        malformed.append(raw_value)

        bad_digest = json.loads(encoded)
        bad_digest["targets"][0]["managed_fields"][0]["value_sha256"] = "nope"
        malformed.append(bad_digest)

        missing_deck = json.loads(encoded)
        del missing_deck["targets"][0]["expected_deck_name"]
        malformed.append(missing_deck)

        invalid_deck = json.loads(encoded)
        invalid_deck["targets"][0]["expected_deck_name"] = 123
        malformed.append(invalid_deck)

        invalid_suspension = json.loads(encoded)
        invalid_suspension["targets"][0]["expected_suspended"] = "false"
        malformed.append(invalid_suspension)

        for payload in malformed:
            with self.subTest(payload=payload), self.assertRaises(
                MutationPostconditionFormatError
            ):
                parse_mutation_postcondition(json.dumps(payload))

        with self.assertRaisesRegex(
            MutationPostconditionFormatError,
            "managed field count",
        ):
            build_note_cards_postcondition(
                _profile(),
                note_key_field="NoteKey",
                targets=((7, "secret-note-key", True, {}),),
            )

        with self.assertRaisesRegex(
            MutationPostconditionFormatError,
            "unknown note",
        ):
            build_note_cards_postcondition(
                _profile(),
                note_key_field="NoteKey",
                targets=((7, "secret-note-key", True, {"Definition": "value"}),),
                expected_deck_names={8: None},
            )

        with self.assertRaisesRegex(
            MutationPostconditionFormatError,
            "expected suspension",
        ):
            build_note_cards_postcondition(
                _profile(),
                note_key_field="NoteKey",
                targets=((7, "secret-note-key", False, {"Definition": "value"}),),
                expected_suspension_by_note_id={7: True},
            )

        self.assertEqual(parse_mutation_postcondition(json.dumps(valid)), _condition())


class _Reader:
    def __init__(
        self,
        notes: list[dict],
        cards: list[dict],
        suspensions: dict[int, bool] | None = None,
    ) -> None:
        self.notes = notes
        self.cards = cards
        self.suspensions = suspensions or {}
        self.note_requests: list[list[int]] = []
        self.card_requests: list[list[int]] = []
        self.suspension_requests: list[list[int]] = []

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.note_requests.append(note_ids)
        return self.notes

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        self.card_requests.append(card_ids)
        return self.cards

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]:
        self.suspension_requests.append(card_ids)
        return {
            card_id: self.suspensions.get(card_id, False)
            for card_id in card_ids
        }


def _profile() -> StudyProfile:
    return StudyProfile(
        profile_id="profile",
        display_name="Profile",
        anki_runtime_id="primary",
        deck_name="Deck",
        model_name="Model",
        card_template_id="template",
    )


def _condition():
    return build_note_cards_postcondition(
        _profile(),
        note_key_field="NoteKey",
        targets=(
            (
                7,
                "secret-note-key",
                True,
                {
                    "Definition": "fresh definition",
                    "Example": "fresh example",
                    "NoteKey": "secret-note-key",
                },
            ),
        ),
    )


def _note_row(
    *,
    note_key: str = "secret-note-key",
    definition: str = "fresh definition",
    example: str = "fresh example",
    card_ids: list[int] | None = None,
) -> dict:
    return {
        "noteId": 7,
        "modelName": "Model",
        "fields": {
            "NoteKey": {"value": note_key},
            "Definition": {"value": definition},
            "Example": {"value": example},
        },
        "cards": [70] if card_ids is None else card_ids,
    }


if __name__ == "__main__":
    unittest.main()
