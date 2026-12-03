"""Tests for exact rollback of pure new-note add operations."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from anki_builder_app.deck_content.models import (
    AddUndoReceipt,
    CardDueChange,
    CreatedNoteReceipt,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationIdentity,
    MutationRecoveryRequiredError,
    PostWriteSyncState,
    PreWriteSyncRetryableError,
)
from anki_builder_app.deck_content.workflows.add_card_undo import (
    AddCardUndoWorkflow,
    AddUndoConflictError,
)
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


class AddCardUndoWorkflowTests(unittest.TestCase):
    def test_deletes_created_note_and_restores_exact_due_values(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1),
                200: _card(200, 20, due=2),
                201: _card(201, 21, due=3),
            },
        )

        result = _workflow(repository).undo(_receipt())

        self.assertEqual(result.deleted_note_count, 1)
        self.assertEqual(result.deleted_card_count, 1)
        self.assertEqual(result.restored_due_count, 2)
        self.assertNotIn(100, repository.note_cards)
        self.assertNotIn(1000, repository.cards)
        self.assertEqual(repository.cards[200]["due"], 1)
        self.assertEqual(repository.cards[201]["due"], 2)
        self.assertEqual(repository.deleted_note_calls, [[100]])
        self.assertEqual(repository.due_update_calls, [{200: 1, 201: 2}])
        self.assertEqual(repository.sync_calls, 2)
        self.assertEqual(
            repository.mutation_events,
            ["sync", "delete_notes", "set_due", "sync"],
        )

    def test_preflight_failure_prevents_every_undo_mutation(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1),
                200: _card(200, 20, due=2),
                201: _card(201, 21, due=3),
            },
            pre_sync_error=ConnectionResetError("offline"),
        )

        with self.assertRaises(PreWriteSyncRetryableError):
            _workflow(repository).undo(_receipt())

        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(repository.ensure_ready_calls, 0)
        self.assertEqual(repository.deleted_note_calls, [])
        self.assertEqual(repository.due_update_calls, [])
        self.assertEqual(repository.mutation_events, ["sync"])

    def test_refuses_changed_queue_without_deleting_note(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1),
                200: _card(200, 20, due=99),
                201: _card(201, 21, due=3),
            },
        )

        with self.assertRaisesRegex(AddUndoConflictError, "queue changed after add"):
            _workflow(repository).undo(_receipt())

        self.assertEqual(repository.deleted_note_calls, [])
        self.assertIn(100, repository.note_cards)
        self.assertEqual(repository.sync_calls, 1)

    def test_refuses_created_card_that_has_been_studied(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1, reps=1),
                200: _card(200, 20, due=2),
                201: _card(201, 21, due=3),
            },
        )

        with self.assertRaisesRegex(AddUndoConflictError, "has been studied"):
            _workflow(repository).undo(_receipt())

        self.assertEqual(repository.deleted_note_calls, [])

    def test_deletes_created_card_that_remains_explicitly_suspended(self) -> None:
        receipt = AddUndoReceipt(
            profile_id="profile-upsert",
            created_notes=_receipt().created_notes,
            suspended_card_ids=(1000,),
        )
        suspended_card = _card(1000, 100, due=1)
        suspended_card["queue"] = -1
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={1000: suspended_card},
        )

        result = _workflow(repository).undo(receipt)

        self.assertEqual(result.deleted_note_count, 1)
        self.assertEqual(repository.deleted_note_calls, [[100]])

    def test_refuses_suspended_receipt_after_user_unsuspends_card(self) -> None:
        receipt = AddUndoReceipt(
            profile_id="profile-upsert",
            created_notes=_receipt().created_notes,
            suspended_card_ids=(1000,),
        )
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={1000: _card(1000, 100, due=1)},
        )

        with self.assertRaisesRegex(AddUndoConflictError, "suspension state"):
            _workflow(repository).undo(receipt)

        self.assertEqual(repository.deleted_note_calls, [])

    def test_retry_finishes_partial_restoration_after_note_deletion(self) -> None:
        repository = FakeUndoRepository(
            note_cards={},
            cards={
                200: _card(200, 20, due=1),
                201: _card(201, 21, due=3),
            },
        )

        result = _workflow(repository).undo(_receipt())

        self.assertEqual(result.restored_due_count, 2)
        self.assertEqual(repository.deleted_note_calls, [])
        self.assertEqual(repository.due_update_calls, [{201: 2}])
        self.assertEqual(repository.cards[200]["due"], 1)
        self.assertEqual(repository.cards[201]["due"], 2)

    def test_already_completed_undo_is_an_explicit_no_change_result(self) -> None:
        repository = FakeUndoRepository(
            note_cards={},
            cards={
                200: _card(200, 20, due=1),
                201: _card(201, 21, due=2),
            },
        )
        coordinator = ImmediateMutationSyncCoordinator()
        workflow = AddCardUndoWorkflow(
            repository=repository,
            mutation_identity=MutationIdentity("already-undone"),
            sync_coordinator=coordinator,
        )

        result = workflow.undo(_receipt())

        self.assertEqual(result.deleted_note_count, 0)
        self.assertEqual(result.deleted_card_count, 0)
        self.assertEqual(result.restored_due_count, 2)
        self.assertEqual(result.mutation.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(coordinator.arm_calls, 0)
        self.assertEqual(coordinator.block_calls, 0)
        self.assertEqual(coordinator.complete_calls, 1)
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(repository.deleted_note_calls, [])
        self.assertEqual(repository.due_update_calls, [])

    def test_sync_transport_failure_preserves_committed_undo_result(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1),
                200: _card(200, 20, due=2),
                201: _card(201, 21, due=3),
            },
            post_sync_error=ConnectionResetError("lost sync response"),
        )

        result = _workflow(repository).undo(_receipt())

        self.assertEqual(result.deleted_note_count, 1)
        self.assertEqual(result.restored_due_count, 2)
        self.assertEqual(result.mutation.sync.state, PostWriteSyncState.PENDING)
        self.assertNotIn(100, repository.note_cards)
        self.assertEqual(repository.cards[200]["due"], 1)
        self.assertEqual(repository.cards[201]["due"], 2)
        self.assertEqual(repository.sync_calls, 2)

    def test_due_failure_after_delete_is_blocked_and_must_not_be_retried(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={
                1000: _card(1000, 100, due=1),
                200: _card(200, 20, due=2),
                201: _card(201, 21, due=3),
            },
            due_update_error=ConnectionResetError("private due detail"),
        )
        coordinator = ImmediateMutationSyncCoordinator()
        workflow = AddCardUndoWorkflow(
            repository=repository,
            mutation_identity=MutationIdentity("partial-undo"),
            sync_coordinator=coordinator,
        )

        with self.assertRaises(MutationRecoveryRequiredError) as raised:
            workflow.undo(_receipt())

        self.assertNotIn(100, repository.note_cards)
        self.assertEqual(repository.sync_calls, 1)
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertIn("Do not retry", str(raised.exception))
        self.assertNotIn("private due detail", str(raised.exception))

    def test_refuses_receipt_for_another_profile(self) -> None:
        repository = FakeUndoRepository(note_cards={}, cards={})
        receipt = AddUndoReceipt(
            profile_id="other-profile",
            created_notes=_receipt().created_notes,
        )

        with self.assertRaisesRegex(AddUndoConflictError, "different study profile"):
            _workflow(repository).undo(receipt)

        self.assertEqual(repository.ensure_ready_calls, 0)

    def test_refuses_changed_card_identity(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (9999,)},
            cards={9999: _card(9999, 100, due=1)},
        )

        with self.assertRaisesRegex(AddUndoConflictError, "different card ids"):
            _workflow(repository).undo(_receipt())

        self.assertEqual(repository.deleted_note_calls, [])

    def test_refuses_created_note_changed_after_add(self) -> None:
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={1000: _card(1000, 100, due=1)},
        )
        receipt = AddUndoReceipt(
            profile_id="profile-upsert",
            created_notes=(
                CreatedNoteReceipt(
                    note_id=100,
                    card_ids=(1000,),
                    label="new",
                    revision="stale-revision",
                ),
            ),
        )

        with self.assertRaisesRegex(AddUndoConflictError, "changed after add"):
            _workflow(repository).undo(receipt)

        self.assertEqual(repository.deleted_note_calls, [])

    def test_refuses_malformed_note_card_ids(self) -> None:
        repository = MalformedNoteUndoRepository(
            note_cards={100: (1000,)},
            cards={1000: _card(1000, 100, due=1)},
        )

        with self.assertRaisesRegex(AddUndoConflictError, "invalid card ids"):
            _workflow(repository).undo(_receipt())

        self.assertEqual(repository.deleted_note_calls, [])

    def test_refuses_conflicting_duplicate_due_changes(self) -> None:
        receipt = AddUndoReceipt(
            profile_id="profile-upsert",
            created_notes=_receipt().created_notes,
            due_changes=(
                CardDueChange(200, 1, 2),
                CardDueChange(200, 4, 5),
            ),
        )
        repository = FakeUndoRepository(
            note_cards={100: (1000,)},
            cards={1000: _card(1000, 100, due=1)},
        )

        with self.assertRaisesRegex(AddUndoConflictError, "conflicting due values"):
            _workflow(repository).undo(receipt)

        self.assertEqual(repository.deleted_note_calls, [])


class FakeUndoRepository:
    """Stateful repository fake for exact rollback tests."""

    def __init__(
        self,
        *,
        note_cards: dict[int, tuple[int, ...]],
        cards: dict[int, dict],
        pre_sync_error: Exception | None = None,
        post_sync_error: Exception | None = None,
        due_update_error: Exception | None = None,
    ) -> None:
        self.profile = SimpleNamespace(profile_id="profile-upsert")
        self.sync_after_write = True
        self.note_cards = dict(note_cards)
        self.cards = {card_id: dict(row) for card_id, row in cards.items()}
        self.deleted_note_calls: list[list[int]] = []
        self.due_update_calls: list[dict[int, int]] = []
        self.sync_calls = 0
        self.pre_sync_error = pre_sync_error
        self.post_sync_error = post_sync_error
        self.due_update_error = due_update_error
        self.ensure_ready_calls = 0
        self.mutation_events: list[str] = []

    def ensure_ready(self) -> None:
        self.ensure_ready_calls += 1

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        return [
            {"noteId": note_id, "cards": list(self.note_cards[note_id])}
            for note_id in note_ids
            if note_id in self.note_cards
        ]

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        return [
            dict(self.cards[card_id])
            for card_id in card_ids
            if card_id in self.cards
        ]

    def delete_notes(self, note_ids: list[int]) -> None:
        self.mutation_events.append("delete_notes")
        self.deleted_note_calls.append(list(note_ids))
        for note_id in note_ids:
            for card_id in self.note_cards.pop(note_id, ()):
                self.cards.pop(card_id, None)

    def set_card_due_values(self, due_by_card_id: dict[int, int]) -> int:
        self.mutation_events.append("set_due")
        self.due_update_calls.append(dict(due_by_card_id))
        if self.due_update_error is not None:
            raise self.due_update_error
        for card_id, due in due_by_card_id.items():
            self.cards[card_id]["due"] = due
        return len(due_by_card_id)

    def sync_full(self) -> None:
        self.sync_calls += 1
        self.mutation_events.append("sync")
        if self.sync_calls == 1 and self.pre_sync_error is not None:
            raise self.pre_sync_error
        if self.sync_calls > 1 and self.post_sync_error is not None:
            raise self.post_sync_error


class MalformedNoteUndoRepository(FakeUndoRepository):
    def notes_info(self, note_ids: list[int]) -> list[dict]:
        return [{"noteId": note_id, "cards": None} for note_id in note_ids]


def _workflow(repository: FakeUndoRepository) -> AddCardUndoWorkflow:
    return AddCardUndoWorkflow(
        repository=repository,
        mutation_identity=MutationIdentity("undo-workflow-test"),
        sync_coordinator=ImmediateMutationSyncCoordinator(),
    )


def _receipt() -> AddUndoReceipt:
    return AddUndoReceipt(
        profile_id="profile-upsert",
        created_notes=(
            CreatedNoteReceipt(
                note_id=100,
                card_ids=(1000,),
                label="new",
                revision=note_revision_from_info(
                    {"noteId": 100, "cards": [1000]}
                ),
            ),
        ),
        due_changes=(
            CardDueChange(card_id=1000, before=10, after=1),
            CardDueChange(card_id=200, before=1, after=2),
            CardDueChange(card_id=201, before=2, after=3),
        ),
    )


def _card(
    card_id: int,
    note_id: int,
    *,
    due: int,
    reps: int = 0,
) -> dict:
    return {
        "cardId": card_id,
        "note": note_id,
        "queue": 0,
        "type": 0,
        "reps": reps,
        "due": due,
    }
