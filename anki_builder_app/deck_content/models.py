"""Dataclasses for generated card candidates and upsert results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.deck_content.mutation_results import MutationResult


@dataclass(slots=True)
class MediaAsset:
    """Local media file that should be stored with a generated note."""

    filename: str
    path: Path


@dataclass(slots=True, kw_only=True)
class GeneratedNoteCandidate:
    """An Anki note candidate rendered by a card template."""

    term: str
    note_key: str
    fields: dict[str, str]
    tags: list[str]
    media: list[MediaAsset]
    display_label: str = ""
    detail_label: str = ""
    pronunciation: str = ""
    pronunciation_label: str = "Pronunciation"

    @property
    def summary_label(self) -> str:
        """Return the human label used in workflow status messages."""

        return self.display_label or self.term or self.note_key

    @property
    def summary_detail(self) -> str:
        """Return a short disambiguating label for workflow status messages."""

        parts = [self.detail_label or "unspecified"]
        if self.pronunciation:
            label = self.pronunciation_label or "Pronunciation"
            parts.append(f"{label}: {self.pronunciation}")
        return "; ".join(parts)


@dataclass(slots=True, frozen=True)
class CardPositioningResult:
    """Queue-position outcome for one add/update target."""

    label: str
    card_ids: tuple[int, ...]
    action: str
    status: str
    reason: str
    current_ranks: tuple[int, ...] = ()
    new_ranks: tuple[int, ...] = ()
    current_due_values: tuple[int, ...] = ()
    new_due_values: tuple[int, ...] = ()
    frequency: int | None = None
    matched_term: str = ""
    updated_due_count: int = 0


@dataclass(slots=True, frozen=True)
class CardDueChange:
    """One exact Anki new-card due-value mutation."""

    card_id: int
    before: int
    after: int


@dataclass(slots=True, frozen=True)
class QueuePositioningBatch:
    """Positioning outcomes plus exact due values needed for rollback."""

    results: tuple[CardPositioningResult, ...] = ()
    due_changes: tuple[CardDueChange, ...] = ()


@dataclass(slots=True, frozen=True)
class CreatedNoteReceipt:
    """Identity of one note created by an add operation."""

    note_id: int
    card_ids: tuple[int, ...]
    label: str
    revision: str


@dataclass(slots=True, frozen=True)
class AddUndoReceipt:
    """Session-scoped data required to undo newly created notes exactly."""

    profile_id: str
    created_notes: tuple[CreatedNoteReceipt, ...]
    due_changes: tuple[CardDueChange, ...] = ()
    suspended_card_ids: tuple[int, ...] = ()


@dataclass(slots=True, frozen=True)
class AddUndoResult:
    """Outcome of deleting new notes and restoring queue due values."""

    deleted_note_count: int
    deleted_card_count: int
    restored_due_count: int
    mutation: MutationResult


@dataclass(slots=True)
class UpsertSummary:
    """Summary returned after adding/updating generated candidates."""

    parsed_terms: list[str]
    total_candidates: int
    added: int
    updated: int
    rejected: int
    candidates: list[GeneratedNoteCandidate | AltFormPatch]
    messages: list[str]
    positioning_results: list[CardPositioningResult]
    mutation: MutationResult
    undo_receipt: AddUndoReceipt | None = None
    suspended: int = 0


@dataclass(slots=True, frozen=True)
class AltFormPatch:
    """Patch request that adds a variant form to an existing canonical card."""

    term: str
    canonical_candidates: tuple[str, ...]
