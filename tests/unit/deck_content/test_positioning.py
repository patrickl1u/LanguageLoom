"""Tests for new-card queue positioning."""

from __future__ import annotations

import unittest
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.corpus_runtime.contracts import FrequencyLookupRequest
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.positioning import (
    CardPositionTarget,
    FrequencyLookupResult,
    MAX_FREQUENCY_TERMS_PER_LOOKUP,
    NewCardPositioningService,
    WordFrequencyRepository,
    _int_field,
)
from anki_builder_app.deck_content.models import CardDueChange, CreatedNoteReceipt
from anki_builder_app.deck_content.workflows.add_card_undo import build_add_undo_receipt
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect import AnkiConnectError
from anki_builder_app.content.corpora.sqlite import connect_immutable


class WordFrequencyRepositoryTests(unittest.TestCase):
    def test_deadline_skips_or_interrupts_sqlite_and_always_closes_connection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frequencies.sqlite3"
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE word_frequency (term TEXT, count INTEGER)")
            connection.executemany("INSERT INTO word_frequency VALUES (?, ?)",
                                   ((str(index), index) for index in range(2_000)))
            connection.commit()
            connection.close()
            repository = WordFrequencyRepository(path)
            with patch("anki_builder_app.deck_content.positioning.connect_immutable") as connect:
                result = repository.frequencies(("1999",), deadline_monotonic=0.0)
                self.assertTrue(result.unavailable_reason)
                self.assertEqual(result.counts, {})
                connect.assert_not_called()

            opened = []

            def open_database(db_path):
                opened.append(connect_immutable(db_path))
                return opened[-1]

            clock = iter((100.0, 100.0, 100.0))
            with (
                patch("anki_builder_app.deck_content.positioning.connect_immutable", side_effect=open_database),
                patch("anki_builder_app.deck_content.positioning.time.monotonic", side_effect=lambda: next(clock, 102.0)),
            ):
                result = repository.frequencies(("1999",), deadline_monotonic=101.0)
            self.assertEqual(result.counts, {})
            self.assertIn("interrupted", result.unavailable_reason)
            self.assertEqual(len(opened), 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                opened[0].execute("SELECT 1")
            self.assertEqual(repository.frequencies(("1999",)).counts, {"1999": 1999})


class NewCardPositioningServiceTests(unittest.TestCase):
    def test_partial_or_ambiguous_due_write_cannot_publish_success_or_undo(self) -> None:
        class PartialRepository(FakePositionRepository):
            def set_card_due_values(self, due_by_card_id):
                self.due_updates.append(dict(due_by_card_id))
                card_id, due = next(iter(due_by_card_id.items()))
                self.cards[card_id]["due"] = due
                raise AnkiConnectError(
                    action="ankiBuilderSetNewCardDueValues", kind=self.failure_kind,
                    message="synthetic later batch failure", retryable=True,
                )

        for kind in (ExternalCallFailureKind.REJECTED, ExternalCallFailureKind.TIMEOUT):
            with self.subTest(kind=kind):
                repository = PartialRepository([_card(1, 101, 0, "one"), _card(2, 102, 1, "two")])
                repository.failure_kind = kind
                with self.assertLogs("anki_builder_app.deck_content.positioning", level="WARNING"):
                    batch = _service(repository).move_to_position(
                        CardPositionTarget((2,), "two", {"Traditional": "two"}),
                        position=0, action="added", reason="synthetic failure",
                    )
                self.assertEqual(repository.cards[2]["due"], 0)
                self.assertEqual(len(repository.due_updates), 1)
                self.assertEqual(batch.results[0].status, "failed")
                self.assertEqual(batch.due_changes, ())
                self.assertIsNone(build_add_undo_receipt(
                    profile_id="synthetic", updated_count=0, positioning_batch=batch,
                    created_notes=(CreatedNoteReceipt(102, (2,), "two", "synthetic-revision"),),
                ))

    def test_queue_uses_supplied_card_fields_without_note_reads(self) -> None:
        repository = FakePositionRepository([_card(1, 101, 0, "one"), _card(2, 102, 1, "two")])
        batch = _service(repository).move_to_position(
            CardPositionTarget((2,), "two", {"Traditional": "two"}),
            position=0, action="re-added", reason="re-added unstudied card",
        )
        self.assertEqual(repository.note_reads, [])
        self.assertEqual(batch.results[0].new_ranks, (1,))

    def test_queue_fetches_only_missing_note_fields_and_preserves_frequency_rank(self) -> None:
        repository = FakePositionRepository([
            _card(1, 101, 0, "high"), _card(2, 102, 1, "low"), _card(3, 103, 2, "target"),
        ])
        repository.missing_card_fields = {1}
        result = _service(repository, frequencies={"high": 100, "target": 50}).position_by_frequency(
            [CardPositionTarget((3,), "target", {"Traditional": "target"})], action="added",
        )
        self.assertEqual(repository.note_reads, [[101]])
        self.assertEqual(result.results[0].new_ranks, (2,))
        self.assertEqual(repository.due_updates, [{3: 1, 2: 2}])

    def test_integer_field_parser_rejects_non_scalar_values(self) -> None:
        self.assertEqual(_int_field({"value": object()}, "value"), 0)
        self.assertEqual(_int_field({"value": "42"}, "value"), 42)

    def test_move_to_front_rewrites_affected_due_slots(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "\u4e00"),
                _card(2, 102, 1, "\u4e8c"),
                _card(3, 103, 2, "\u4e09"),
            ]
        )
        service = _service(repository)

        batch = service.move_to_position(
            CardPositionTarget(card_ids=(3,), label="\u4e09", fields={"Traditional": "\u4e09"}),
            position=0,
            action="re-added",
            reason="re-added unstudied card",
        )

        self.assertEqual(batch.results[0].current_ranks, (3,))
        self.assertEqual(batch.results[0].new_ranks, (1,))
        self.assertEqual(batch.results[0].current_due_values, (2,))
        self.assertEqual(batch.results[0].new_due_values, (0,))
        self.assertEqual(
            batch.due_changes,
            (
                CardDueChange(3, 2, 0),
                CardDueChange(1, 0, 1),
                CardDueChange(2, 1, 2),
            ),
        )
        self.assertEqual(repository.due_updates, [{3: 0, 1: 1, 2: 2}])

    def test_move_normalizes_duplicate_due_slots(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "\u4e00"),
                _card(2, 102, 0, "\u4e8c"),
                _card(3, 103, 0, "\u4e09"),
            ]
        )
        service = _service(repository)

        service.move_to_position(
            CardPositionTarget(card_ids=(3,), label="\u4e09", fields={"Traditional": "\u4e09"}),
            position=0,
            action="re-added",
            reason="re-added unstudied card",
        )

        self.assertEqual(repository.due_updates, [{1: 1, 2: 2}])

    def test_move_reports_ranks_separately_from_sparse_anki_due_values(self) -> None:
        due_values = [*range(2, 296), 298, *range(299, 1070), 1439]
        repository = FakePositionRepository(
            [
                _card(card_id, 10_000 + card_id, due, f"term-{card_id}")
                for card_id, due in enumerate(due_values, start=1)
            ]
        )
        service = _service(repository)

        batch = service.move_to_position(
            CardPositionTarget(
                card_ids=(1067,),
                label="target",
                fields={"Traditional": "target"},
            ),
            position=294,
            action="added",
            reason="frequency rank",
        )

        result = batch.results[0]
        self.assertEqual(result.current_ranks, (1067,))
        self.assertEqual(result.new_ranks, (295,))
        self.assertEqual(result.current_due_values, (1439,))
        self.assertEqual(result.new_due_values, (298,))
        self.assertEqual(result.updated_due_count, 773)

    def test_frequency_insert_preserves_existing_ties_after_equal_frequency(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "\u9ad8"),
                _card(2, 102, 1, "\u5e73"),
                _card(3, 103, 2, "\u65b0"),
                _card(4, 104, 3, "\u4f4e"),
            ]
        )
        service = _service(
            repository,
            frequencies={
                "\u9ad8": 100,
                "\u5e73": 50,
                "\u65b0": 50,
                "\u4f4e": 1,
            },
        )

        batch = service.position_by_frequency(
            [
                CardPositionTarget(
                    card_ids=(3,),
                    label="\u65b0",
                    fields={"Traditional": "\u65b0"},
                )
            ],
            action="added",
        )

        self.assertEqual(batch.results[0].current_ranks, (3,))
        self.assertEqual(batch.results[0].new_ranks, (3,))
        self.assertEqual(batch.results[0].current_due_values, (2,))
        self.assertEqual(batch.results[0].new_due_values, (2,))
        self.assertEqual(batch.results[0].frequency, 50)
        self.assertEqual(batch.due_changes, ())
        self.assertEqual(repository.due_updates, [])

    def test_frequency_insert_moves_new_card_before_lower_frequency(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "\u9ad8"),
                _card(2, 102, 1, "\u4f4e"),
                _card(3, 103, 2, "\u65b0"),
            ]
        )
        service = _service(
            repository,
            frequencies={"\u9ad8": 100, "\u65b0": 50, "\u4f4e": 1},
        )

        batch = service.position_by_frequency(
            [CardPositionTarget(card_ids=(3,), label="\u65b0", fields={"Traditional": "\u65b0"})],
            action="added",
        )

        self.assertEqual(batch.results[0].current_ranks, (3,))
        self.assertEqual(batch.results[0].new_ranks, (2,))
        self.assertEqual(batch.results[0].current_due_values, (2,))
        self.assertEqual(batch.results[0].new_due_values, (1,))
        self.assertEqual(
            batch.due_changes,
            (CardDueChange(3, 2, 1), CardDueChange(2, 1, 2)),
        )
        self.assertEqual(repository.due_updates, [{3: 1, 2: 2}])

    def test_frequency_rank_uses_whole_unsorted_queue_without_reordering_existing(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "front-low"),
                _card(2, 102, 1, "later-high"),
                _card(3, 103, 2, "new-medium"),
                _card(4, 104, 3, "later-low"),
            ]
        )
        service = _service(
            repository,
            frequencies={
                "front-low": 1,
                "later-high": 100,
                "new-medium": 50,
                "later-low": 10,
            },
        )

        batch = service.position_by_frequency(
            [
                CardPositionTarget(
                    card_ids=(3,),
                    label="new-medium",
                    fields={"Traditional": "new-medium"},
                )
            ],
            action="added",
        )

        self.assertEqual(batch.results[0].new_ranks, (2,))
        self.assertEqual(batch.results[0].reason, "frequency rank")
        self.assertEqual(_ordered_card_ids(repository), [1, 3, 2, 4])

    def test_frequency_rank_allows_highest_new_card_at_front(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "front"),
                _card(2, 102, 1, "later"),
                _card(3, 103, 2, "new-high"),
            ]
        )
        service = _service(
            repository,
            frequencies={"front": 10, "later": 100, "new-high": 200},
        )

        batch = service.position_by_frequency(
            [
                CardPositionTarget(
                    card_ids=(3,),
                    label="new-high",
                    fields={"Traditional": "new-high"},
                )
            ],
            action="added",
        )

        self.assertEqual(batch.results[0].new_ranks, (1,))
        self.assertEqual(_ordered_card_ids(repository), [3, 1, 2])

    def test_frequency_rank_places_equal_new_targets_after_existing_ties(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "existing-high"),
                _card(2, 102, 1, "existing-tie"),
                _card(3, 103, 2, "new-tie-a"),
                _card(4, 104, 3, "new-tie-b"),
            ]
        )
        service = _service(
            repository,
            frequencies={
                "existing-high": 100,
                "existing-tie": 50,
                "new-tie-a": 50,
                "new-tie-b": 50,
            },
        )

        batch = service.position_by_frequency(
            [
                CardPositionTarget(
                    card_ids=(3,),
                    label="new-tie-a",
                    fields={"Traditional": "new-tie-a"},
                ),
                CardPositionTarget(
                    card_ids=(4,),
                    label="new-tie-b",
                    fields={"Traditional": "new-tie-b"},
                ),
            ],
            action="added",
        )

        self.assertEqual(
            [result.new_ranks for result in batch.results],
            [(3,), (4,)],
        )
        self.assertEqual(_ordered_card_ids(repository), [1, 2, 3, 4])
        self.assertEqual(repository.due_updates, [])

    def test_frequency_unavailable_skips_without_due_update(self) -> None:
        repository = FakePositionRepository([_card(1, 101, 0, "\u65b0")])
        service = _service(
            repository,
            unavailable_reason=(
                "1 validation error for FrequencyLookupRequest\n"
                "https://errors.pydantic.dev/2.13/v/too_long"
            ),
        )

        with self.assertLogs(
            "anki_builder_app.deck_content.positioning",
            level="WARNING",
        ) as captured:
            batch = service.position_by_frequency(
                [
                    CardPositionTarget(
                        card_ids=(1,),
                        label="\u65b0",
                        fields={"Traditional": "\u65b0"},
                    )
                ],
                action="added",
            )

        self.assertEqual(batch.results[0].status, "skipped")
        self.assertEqual(
            batch.results[0].reason,
            "frequency ranking is temporarily unavailable; "
            "queue position was left unchanged",
        )
        self.assertNotIn("pydantic", batch.results[0].reason)
        self.assertIn("batch=1", captured.output[0])
        self.assertNotIn("pydantic", captured.output[0])
        self.assertEqual(batch.due_changes, ())
        self.assertEqual(repository.due_updates, [])

    def test_large_frequency_queue_uses_contract_safe_batches(self) -> None:
        total_terms = 13_178
        repository = FakePositionRepository(
            [
                _card(
                    index + 1,
                    100_000 + index,
                    index,
                    f"term-{index:05d}",
                )
                for index in range(total_terms)
            ]
        )
        frequencies = FakeFrequencyRepository()
        service = _service(repository, frequency_repository=frequencies)

        batch = service.position_by_frequency(
            [
                CardPositionTarget(
                    card_ids=(total_terms,),
                    label="term-13177",
                    fields={"Traditional": "term-13177"},
                )
            ],
            action="added",
        )

        self.assertEqual(batch.results[0].status, "unchanged")
        self.assertEqual(
            [len(terms) for terms in frequencies.calls],
            [MAX_FREQUENCY_TERMS_PER_LOOKUP, 3_178],
        )
        for terms in frequencies.calls:
            FrequencyLookupRequest(terms=list(terms))
        self.assertEqual(repository.due_updates, [])

    def test_later_frequency_batch_failure_discards_partial_counts(self) -> None:
        total_terms = MAX_FREQUENCY_TERMS_PER_LOOKUP + 1
        repository = FakePositionRepository(
            [
                _card(
                    index + 1,
                    100_000 + index,
                    index,
                    f"term-{index:05d}",
                )
                for index in range(total_terms)
            ]
        )
        frequencies = FakeFrequencyRepository(
            frequencies={"term-00000": 100},
            unavailable_reason=(
                "1 validation error for FrequencyLookupRequest\n"
                "https://errors.pydantic.dev/2.13/v/too_long"
            ),
            unavailable_on_call=2,
        )
        service = _service(repository, frequency_repository=frequencies)

        with self.assertLogs(
            "anki_builder_app.deck_content.positioning",
            level="WARNING",
        ) as captured:
            batch = service.position_by_frequency(
                [
                    CardPositionTarget(
                        card_ids=(total_terms,),
                        label="term-10000",
                        fields={"Traditional": "term-10000"},
                    )
                ],
                action="added",
            )

        self.assertEqual([len(terms) for terms in frequencies.calls], [10_000, 1])
        self.assertEqual(batch.results[0].status, "skipped")
        self.assertIn("queue position was left unchanged", batch.results[0].reason)
        self.assertNotIn("pydantic", batch.results[0].reason)
        self.assertIn("batch=2", captured.output[0])
        self.assertNotIn("pydantic", captured.output[0])
        self.assertEqual(repository.due_updates, [])

    def test_studied_card_is_not_repositioned(self) -> None:
        repository = FakePositionRepository([_card(1, 101, 0, "\u820a", reps=3)])
        service = _service(repository)

        batch = service.move_to_position(
            CardPositionTarget(card_ids=(1,), label="\u820a", fields={"Traditional": "\u820a"}),
            position=0,
            action="re-added",
            reason="re-added unstudied card",
        )

        self.assertEqual(batch.results[0].status, "skipped")
        self.assertEqual(batch.results[0].reason, "not an unstudied new card")
        self.assertEqual(batch.due_changes, ())
        self.assertEqual(repository.due_updates, [])

    def test_due_verification_rejects_missing_updated_card(self) -> None:
        repository = FakePositionRepository(
            [
                _card(1, 101, 0, "one"),
                _card(2, 102, 1, "two"),
            ],
            omit_after_update={1},
        )
        service = _service(repository)

        with self.assertLogs(
            "anki_builder_app.deck_content.positioning",
            level="WARNING",
        ) as captured:
            batch = service.move_to_position(
                CardPositionTarget(
                    card_ids=(2,),
                    label="two",
                    fields={"Traditional": "two"},
                ),
                position=0,
                action="re-added",
                reason="re-added unstudied card",
            )

        self.assertEqual(batch.results[0].status, "failed")
        self.assertEqual(
            batch.results[0].reason,
            "automatic queue positioning could not be verified; "
            "check its position in Anki",
        )
        self.assertIn("failure_kind=invalid_response", captured.output[0])
        self.assertIn("provider_operation=cardsInfo", captured.output[0])
        self.assertNotIn("missing from cardsInfo", captured.output[0])
        self.assertEqual(batch.due_changes, ())


class FakePositionRepository:
    def __init__(
        self,
        cards: list[dict],
        *,
        omit_after_update: set[int] | None = None,
    ) -> None:
        self.cards = {int(card["cardId"]): dict(card) for card in cards}
        self.due_updates: list[dict[int, int]] = []
        self.omit_after_update = omit_after_update or set()
        self.note_reads: list[list[int]] = []
        self.missing_card_fields: set[int] = set()

    def find_profile_new_card_ids(self) -> list[int]:
        return list(self.cards)

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        omitted = self.omit_after_update if self.due_updates else set()
        return [
            {key: value for key, value in self.cards[card_id].items()
             if key != "fields" or card_id not in self.missing_card_fields}
            for card_id in card_ids
            if card_id in self.cards and card_id not in omitted
        ]

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.note_reads.append(note_ids)
        cards_by_note = {row["note"]: row for row in self.cards.values()}
        return [
            {"noteId": note_id, "fields": cards_by_note[note_id]["fields"]}
            for note_id in note_ids
            if note_id in cards_by_note
        ]

    def set_card_due_values(self, due_by_card_id: dict[int, int]) -> int:
        self.due_updates.append(dict(due_by_card_id))
        for card_id, due in due_by_card_id.items():
            self.cards[card_id]["due"] = due
        return len(due_by_card_id)


class FakeFrequencyRepository:
    def __init__(
        self,
        frequencies: dict[str, int] | None = None,
        unavailable_reason: str = "",
        *,
        unavailable_on_call: int | None = None,
    ) -> None:
        self.frequencies_by_term = frequencies or {}
        self.unavailable_reason = unavailable_reason
        self.unavailable_on_call = unavailable_on_call
        self.calls: list[tuple[str, ...]] = []

    def frequencies(self, terms):
        requested = tuple(terms)
        self.calls.append(requested)
        unavailable = self.unavailable_reason and (
            self.unavailable_on_call is None
            or len(self.calls) == self.unavailable_on_call
        )
        return FrequencyLookupResult(
            counts={
                term: self.frequencies_by_term.get(term, 0)
                for term in requested
            },
            unavailable_reason=self.unavailable_reason if unavailable else "",
        )


def _service(
    repository: FakePositionRepository,
    *,
    frequencies: dict[str, int] | None = None,
    unavailable_reason: str = "",
    frequency_repository: FakeFrequencyRepository | None = None,
) -> NewCardPositioningService:
    return NewCardPositioningService(
        repository=repository,
        card_template=ChineseVocabTemplate(),
        frequency_repository=(
            frequency_repository
            or FakeFrequencyRepository(frequencies, unavailable_reason)
        ),
    )


def _ordered_card_ids(repository: FakePositionRepository) -> list[int]:
    return [
        card_id
        for card_id, _row in sorted(
            repository.cards.items(),
            key=lambda item: (int(item[1]["due"]), item[0]),
        )
    ]


def _card(card_id: int, note_id: int, due: int, term: str, *, reps: int = 0) -> dict:
    return {
        "cardId": card_id,
        "note": note_id,
        "queue": 0,
        "type": 0,
        "reps": reps,
        "due": due,
        "fields": {
            "Traditional": {"value": term},
            "Simplified": {"value": term},
        },
    }


if __name__ == "__main__":
    unittest.main()
