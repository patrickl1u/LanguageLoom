"""Small Anki integration models shared by bot commands and AnkiConnect facade."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Iterator
from typing import Literal


CARD_DUE_BATCH_SIZE = 500


def card_due_update_batches(
    due_by_card_id: dict[int, int], batch_size: int,
) -> Iterator[list[dict[str, int]]]:
    """Validate the complete request before yielding bounded due-only batches."""

    if type(batch_size) is not int or not 1 <= batch_size <= CARD_DUE_BATCH_SIZE:
        raise ValueError("due batch size must be between 1 and 500")
    updates = []
    for card_id, due in due_by_card_id.items():
        if type(card_id) is not int or not 0 < card_id < 2**63:
            raise ValueError("due updates require positive card IDs")
        if type(due) is not int or not -(2**31) <= due < 2**31:
            raise ValueError("due must be a signed 32-bit integer")
        updates.append({"card": card_id, "due": due})
    for start in range(0, len(updates), batch_size):
        yield updates[start : start + batch_size]


@dataclass(slots=True)
class ExistingNote:
    """Existing Anki note identity and associated card ids."""

    note_id: int
    card_ids: list[int]


@dataclass(frozen=True, slots=True)
class MediaStoreReceipt:
    """Verified media result and whether the target was absent at preflight.

    Absence at preflight is observational, not proof that this caller created the
    file: an identical concurrent writer can win the race before storage.
    """

    filename: str
    size: int
    sha256: str
    absent_at_preflight: bool


MediaStoreAttemptStatus = Literal[
    "verified",
    "orphaned_rename",
    "requested_conflict",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class MediaStoreAttemptOutcome:
    """Recoverable evidence for one member of an interrupted media batch."""

    requested_filename: str
    expected_size: int
    expected_sha256: str
    status: MediaStoreAttemptStatus
    returned_filename: str | None = None
