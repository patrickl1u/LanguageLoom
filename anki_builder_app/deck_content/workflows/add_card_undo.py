"""Exact rollback for pure new-note add operations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from anki_builder_app.deck_content.models import (
    AddUndoReceipt,
    AddUndoResult,
    CardDueChange,
    CreatedNoteReceipt,
    QueuePositioningBatch,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationSyncCoordinator,
    MutationIdentity,
    MutationWriteGuard,
    armed_mutation,
    no_change_mutation,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.revision import note_revision_from_info


class AddUndoConflictError(RuntimeError):
    """Raised when Anki changed after an add and exact rollback is unsafe."""


def build_add_undo_receipt(
    *,
    profile_id: str,
    created_notes: tuple[CreatedNoteReceipt, ...],
    positioning_batch: QueuePositioningBatch,
    updated_count: int,
    suspended_card_ids: tuple[int, ...] = (),
) -> AddUndoReceipt | None:
    """Return an exact rollback receipt for a pure new-note add operation."""

    if (
        not created_notes
        or updated_count
        or any(result.status == "failed" for result in positioning_batch.results)
    ):
        return None
    return AddUndoReceipt(
        profile_id=profile_id,
        created_notes=created_notes,
        due_changes=positioning_batch.due_changes,
        suspended_card_ids=suspended_card_ids,
    )


@dataclass(frozen=True)
class AddCardUndoWorkflow:
    """Delete newly created notes and restore exact pre-add queue values."""

    repository: AnkiNoteRepository
    mutation_identity: MutationIdentity
    sync_coordinator: MutationSyncCoordinator

    def undo(self, receipt: AddUndoReceipt) -> AddUndoResult:
        """Apply a validated, retryable rollback without frequency reranking."""

        if receipt.profile_id != self.repository.profile.profile_id:
            raise AddUndoConflictError(
                "undo receipt belongs to a different study profile"
            )
        if not receipt.created_notes:
            raise AddUndoConflictError("undo receipt contains no newly created notes")

        pre_sync = self.sync_coordinator.preflight(self.repository)
        self.repository.ensure_ready()
        note_ids = [created.note_id for created in receipt.created_notes]
        if len(set(note_ids)) != len(note_ids):
            raise AddUndoConflictError("undo receipt contains duplicate note ids")
        note_rows = self.repository.notes_info(note_ids)
        note_by_id = {
            _positive_int(row.get("noteId")): row
            for row in note_rows
            if _positive_int(row.get("noteId"))
        }
        created_card_ids: set[int] = set()
        deleting_card_ids: set[int] = set()
        for created in receipt.created_notes:
            row = note_by_id.get(created.note_id)
            if row is None:
                created_card_ids.update(created.card_ids)
                continue
            raw_card_ids = row.get("cards")
            if not isinstance(raw_card_ids, (list, tuple)):
                raise AddUndoConflictError(
                    f"newly added note {created.note_id} returned invalid card ids"
                )
            actual_card_ids = tuple(
                card_id
                for value in raw_card_ids
                if (card_id := _positive_int(value))
            )
            if created.card_ids and set(actual_card_ids) != set(created.card_ids):
                raise AddUndoConflictError(
                    f"newly added note {created.note_id} has different card ids"
                )
            if note_revision_from_info(row) != created.revision:
                raise AddUndoConflictError(
                    f"newly added note {created.note_id} changed after add"
                )
            created_card_ids.update(actual_card_ids or created.card_ids)
            deleting_card_ids.update(actual_card_ids or created.card_ids)

        suspended_card_ids = tuple(
            dict.fromkeys(
                card_id
                for card_id in receipt.suspended_card_ids
                if isinstance(card_id, int)
                and not isinstance(card_id, bool)
                and card_id > 0
            )
        )
        if len(suspended_card_ids) != len(receipt.suspended_card_ids):
            raise AddUndoConflictError(
                "undo receipt contains invalid or duplicate suspended card ids"
            )
        if not set(suspended_card_ids).issubset(created_card_ids):
            raise AddUndoConflictError(
                "undo receipt suspends a card outside the newly created family"
            )

        due_change_by_card: dict[int, CardDueChange] = {}
        for change in receipt.due_changes:
            existing = due_change_by_card.get(change.card_id)
            if existing is not None and existing != change:
                raise AddUndoConflictError(
                    f"undo receipt has conflicting due values for card {change.card_id}"
                )
            due_change_by_card[change.card_id] = change

        restored_changes = {
            card_id: change
            for card_id, change in due_change_by_card.items()
            if card_id not in created_card_ids
        }
        inspected_card_ids = sorted(created_card_ids | set(restored_changes))
        card_rows = self.repository.cards_info(inspected_card_ids)
        card_by_id = {
            _positive_int(row.get("cardId")): row
            for row in card_rows
            if _positive_int(row.get("cardId"))
        }
        existing_created_card_ids = {
            card_id
            for created in receipt.created_notes
            if created.note_id in note_by_id
            for card_id in created.card_ids
        }

        for card_id in created_card_ids:
            row = card_by_id.get(card_id)
            if row is None:
                if card_id in existing_created_card_ids:
                    raise AddUndoConflictError(
                        f"newly added card {card_id} no longer exists"
                    )
                continue
            expected_queue = -1 if card_id in suspended_card_ids else 0
            if not _is_unstudied_new_card(row, expected_queue=expected_queue):
                raise AddUndoConflictError(
                    f"newly added card {card_id} has been studied, rescheduled, "
                    "or changed suspension state"
                )

        due_to_restore: dict[int, int] = {}
        for card_id, change in restored_changes.items():
            row = card_by_id.get(card_id)
            if row is None:
                raise AddUndoConflictError(f"displaced card {card_id} no longer exists")
            if not _is_unstudied_new_card(row):
                raise AddUndoConflictError(
                    f"displaced card {card_id} is no longer an unstudied new card"
                )
            current_due = _int_value(row.get("due"))
            if current_due == change.after:
                due_to_restore[card_id] = change.before
            elif current_due != change.before:
                raise AddUndoConflictError(
                    f"queue changed after add: card {card_id} has due={current_due}, "
                    f"expected {change.after}"
                )

        existing_note_ids = sorted(
            note_id for note_id in note_ids if note_id in note_by_id
        )
        started_mutation = armed_mutation(
            self.mutation_identity,
            pre_sync=pre_sync,
        )
        mutation_guard = MutationWriteGuard(
            self.sync_coordinator,
            self.repository,
            started_mutation,
        )
        if existing_note_ids:
            mutation_guard.run(
                lambda: self.repository.delete_notes(existing_note_ids),
                may_write=True,
            )
        if due_to_restore:
            mutation_guard.run(
                lambda: self.repository.set_card_due_values(due_to_restore),
                may_write=True,
            )
        mutation_guard.run(
            lambda: _verify_restored_due_values(
                self.repository,
                restored_changes,
            )
        )
        result = AddUndoResult(
            deleted_note_count=len(existing_note_ids),
            deleted_card_count=len(deleting_card_ids),
            restored_due_count=len(restored_changes),
            mutation=(
                mutation_guard.mutation
                if mutation_guard.write_started
                else no_change_mutation(
                    self.mutation_identity,
                    pre_sync=pre_sync,
                )
            ),
        )
        return AddUndoResult(
            deleted_note_count=result.deleted_note_count,
            deleted_card_count=result.deleted_card_count,
            restored_due_count=result.restored_due_count,
            mutation=self.sync_coordinator.complete(
                self.repository,
                result.mutation,
            ),
        )


def _verify_restored_due_values(
    repository: AnkiNoteRepository,
    restored_changes: Mapping[int, CardDueChange],
) -> None:
    if not restored_changes:
        return
    rows = repository.cards_info(sorted(restored_changes))
    due_by_card = {
        _positive_int(row.get("cardId")): _int_value(row.get("due"))
        for row in rows
        if _positive_int(row.get("cardId"))
    }
    mismatches = [
        f"{card_id}: expected due={change.before}, got {due_by_card.get(card_id)!r}"
        for card_id, change in restored_changes.items()
        if due_by_card.get(card_id) != change.before
    ]
    if mismatches:
        raise AddUndoConflictError(
            "undo due verification failed: " + "; ".join(mismatches[:5])
        )


def _is_unstudied_new_card(
    row: Mapping[str, object],
    *,
    expected_queue: int = 0,
) -> bool:
    return (
        all(field_name in row for field_name in ("queue", "type", "reps"))
        and _int_value(row.get("queue")) == expected_queue
        and _int_value(row.get("type")) == 0
        and _int_value(row.get("reps")) == 0
    )


def _positive_int(value: object) -> int:
    parsed = _int_value(value)
    return parsed if parsed > 0 else 0


def _int_value(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        return 0
    try:
        return int(value)
    except ValueError:
        return 0
