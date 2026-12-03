"""New-card queue positioning for profile-scoped Anki decks."""

from __future__ import annotations

import html
import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Protocol

from anki_builder_app.deck_content.models import (
    CardDueChange,
    CardPositioningResult,
    QueuePositioningBatch,
)
from anki_builder_app.content.corpora.sqlite import connect_immutable
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect.client import AnkiConnectError
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
logger = logging.getLogger(__name__)

FREQUENCY_POSITIONING_UNAVAILABLE_REASON = (
    "frequency ranking is temporarily unavailable; queue position was left unchanged"
)
POSITIONING_FAILURE_REASON = (
    "automatic queue positioning could not be verified; check its position in Anki"
)
MAX_FREQUENCY_TERMS_PER_LOOKUP = 10_000


@dataclass(frozen=True, slots=True)
class CardPositionTarget:
    """One note/candidate whose Anki cards should be queue-positioned."""

    card_ids: tuple[int, ...]
    label: str
    fields: Mapping[str, str]
    fallback_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class NewCardQueueItem:
    """One eligible unstudied new card in the profile queue."""

    card_id: int
    note_id: int
    due: int
    position: int
    fields: Mapping[str, str]
    display_term: str
    terms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FrequencyLookupResult:
    """Batch frequency lookup result."""

    counts: dict[str, int]
    unavailable_reason: str = ""


class WordFrequencyLookupRepository(Protocol):
    """Batch frequency lookup used by queue positioning."""

    def frequencies(self, terms: Iterable[str]) -> FrequencyLookupResult:
        """Return corpus counts for the requested terms."""


@dataclass(frozen=True, slots=True)
class ScoredQueueItem:
    """Queue item with its matched corpus frequency."""

    item: NewCardQueueItem
    matched_term: str
    frequency: int


class WordFrequencyRepository:
    """Read word frequencies from the generated SQLite frequency database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    def frequencies(
        self, terms: Iterable[str], *, deadline_monotonic: float | None = None
    ) -> FrequencyLookupResult:
        """Return counts for terms, or an unavailable reason when the DB is absent."""

        unique_terms = sorted({term for term in terms if term})
        if not unique_terms:
            return FrequencyLookupResult(counts={})
        if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
            return FrequencyLookupResult(counts={}, unavailable_reason="frequency deadline exceeded")
        if not self.db_path.exists():
            return FrequencyLookupResult(counts={}, unavailable_reason=f"frequency DB not found: {self.db_path}")

        counts: dict[str, int] = {}
        try:
            connection = connect_immutable(self.db_path)
            try:
                if deadline_monotonic is not None:
                    connection.set_progress_handler(
                        lambda: int(time.monotonic() >= deadline_monotonic), 1_000
                    )
                for chunk in _chunks(unique_terms, 500):
                    if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                        return FrequencyLookupResult(counts={}, unavailable_reason="frequency deadline exceeded")
                    placeholders = ", ".join("?" for _ in chunk)
                    rows = connection.execute(
                        f"SELECT term, count FROM word_frequency WHERE term IN ({placeholders})",
                        chunk,
                    )
                    for term, count in rows:
                        counts[str(term)] = int(count)
                if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                    return FrequencyLookupResult(counts={}, unavailable_reason="frequency deadline exceeded")
            finally:
                connection.close()
        except sqlite3.Error as exc:
            return FrequencyLookupResult(counts={}, unavailable_reason=f"frequency DB unavailable: {exc}")
        return FrequencyLookupResult(counts=counts)


@dataclass(frozen=True)
class NewCardPositioningServiceFactory:
    """Bind positioning to a repository inside an active Anki session."""

    card_template: CardTemplate
    frequency_repository: WordFrequencyLookupRepository

    def create(
        self,
        repository: AnkiNoteRepository,
    ) -> NewCardPositioningService:
        return NewCardPositioningService(
            repository=repository,
            card_template=self.card_template,
            frequency_repository=self.frequency_repository,
        )


class NewCardPositioningService:
    """Move unstudied new cards within a profile deck's new-card queue."""

    def __init__(
        self,
        *,
        repository: AnkiNoteRepository,
        card_template: CardTemplate,
        frequency_repository: WordFrequencyLookupRepository,
    ) -> None:
        self.repository = repository
        self.card_template = card_template
        self.frequency_repository = frequency_repository

    def move_to_position(
        self,
        target: CardPositionTarget,
        *,
        position: int,
        action: str,
        reason: str,
    ) -> QueuePositioningBatch:
        """Move a target block to an arbitrary zero-based queue position."""

        try:
            queue = self._load_queue()
            eligible_ids = {item.card_id for item in queue}
            target_ids = tuple(card_id for card_id in target.card_ids if card_id in eligible_ids)
            if not target_ids:
                return QueuePositioningBatch(
                    results=(
                        self._skipped_result(
                            target,
                            action,
                            "not an unstudied new card",
                        ),
                    )
                )

            desired_order = insert_targets_at_position(queue, target_ids, position)
            current_ranks = _target_ranks(queue, target_ids)
            new_ranks = _target_ranks(desired_order, target_ids)
            current_due_values = _target_current_due_values(queue, target_ids)
            new_due_values = _target_assigned_due_values(
                queue,
                desired_order,
                target_ids,
            )
            updated, due_changes = self._apply_order(queue, desired_order)
            return QueuePositioningBatch(
                results=(
                    CardPositioningResult(
                        label=target.label,
                        card_ids=target_ids,
                        action=action,
                        status="moved" if current_ranks != new_ranks else "unchanged",
                        reason=reason,
                        current_ranks=current_ranks,
                        new_ranks=new_ranks,
                        current_due_values=current_due_values,
                        new_due_values=new_due_values,
                        updated_due_count=updated,
                    ),
                ),
                due_changes=due_changes,
            )
        except AnkiConnectError as exc:
            return self._failed_batch((target,), action, exc)

    def position_by_frequency(
        self,
        targets: Iterable[CardPositionTarget],
        *,
        action: str,
    ) -> QueuePositioningBatch:
        """Rank new targets by frequency without reordering existing queue cards."""

        target_list = list(targets)
        if not target_list:
            return QueuePositioningBatch()

        try:
            queue = self._load_queue()
        except AnkiConnectError as exc:
            return self._failed_batch(target_list, action, exc)

        eligible_ids = {item.card_id for item in queue}
        eligible_targets = [
            target
            for target in target_list
            if any(card_id in eligible_ids for card_id in target.card_ids)
        ]
        results = [
            self._skipped_result(target, action, "not an unstudied new card")
            for target in target_list
            if target not in eligible_targets
        ]
        if not eligible_targets:
            return QueuePositioningBatch(results=tuple(results))

        target_terms = {
            term
            for target in eligible_targets
            for term in self._target_terms(target)
        }
        queue_terms = {term for item in queue for term in item.terms}
        frequency_lookup = self._frequency_counts(queue_terms | target_terms)
        if frequency_lookup.unavailable_reason:
            return QueuePositioningBatch(
                results=(
                    *results,
                    *(
                    CardPositioningResult(
                        label=target.label,
                        card_ids=tuple(card_id for card_id in target.card_ids if card_id in eligible_ids),
                        action=action,
                        status="skipped",
                        reason=FREQUENCY_POSITIONING_UNAVAILABLE_REASON,
                    )
                    for target in eligible_targets
                    ),
                )
            )

        scored_by_card = {
            item.card_id: ScoredQueueItem(item, *_best_frequency(item.terms, frequency_lookup.counts))
            for item in queue
        }
        target_scores = [
            (
                target,
                *_best_frequency(self._target_terms(target), frequency_lookup.counts),
            )
            for target in eligible_targets
        ]
        target_scores.sort(key=lambda scored: (-scored[2], _first_target_position(queue, scored[0]), scored[0].label))

        target_id_set = {
            card_id
            for target in eligible_targets
            for card_id in target.card_ids
            if card_id in eligible_ids
        }
        existing_order = [
            item for item in queue if item.card_id not in target_id_set
        ]
        desired_order = list(existing_order)
        placed_target_cards = 0
        for target, _matched_term, frequency in target_scores:
            target_ids = tuple(card_id for card_id in target.card_ids if card_id in eligible_ids)
            target_items = [item for item in queue if item.card_id in target_ids]
            higher_or_equal_existing = sum(
                1
                for item in existing_order
                if scored_by_card[item.card_id].frequency >= frequency
            )
            insert_at = higher_or_equal_existing + placed_target_cards
            desired_order[insert_at:insert_at] = target_items
            placed_target_cards += len(target_items)

        try:
            updated, due_changes = self._apply_order(queue, desired_order)
        except AnkiConnectError as exc:
            return self._failed_batch(target_list, action, exc)

        results_by_target: list[CardPositioningResult] = []
        for target, matched_term, frequency in target_scores:
            target_ids = tuple(card_id for card_id in target.card_ids if card_id in eligible_ids)
            current_ranks = _target_ranks(queue, target_ids)
            new_ranks = _target_ranks(desired_order, target_ids)
            results_by_target.append(
                CardPositioningResult(
                    label=target.label,
                    card_ids=target_ids,
                    action=action,
                    status="moved" if current_ranks != new_ranks else "unchanged",
                    reason="frequency rank",
                    current_ranks=current_ranks,
                    new_ranks=new_ranks,
                    current_due_values=_target_current_due_values(
                        queue,
                        target_ids,
                    ),
                    new_due_values=_target_assigned_due_values(
                        queue,
                        desired_order,
                        target_ids,
                    ),
                    frequency=frequency,
                    matched_term=matched_term,
                    updated_due_count=updated,
                )
            )
        return QueuePositioningBatch(
            results=(*results, *results_by_target),
            due_changes=due_changes,
        )

    def _load_queue(self) -> list[NewCardQueueItem]:
        card_ids = self.repository.find_profile_new_card_ids()
        rows = [row for row in self.repository.cards_info(card_ids) if _is_unstudied_new_card(row)]
        note_fields = self._note_fields(rows)
        items: list[NewCardQueueItem] = []
        for row in rows:
            card_id = _int_field(row, "cardId")
            if card_id <= 0:
                continue
            note_id = _note_id(row)
            fields = _fields_from_row(row) or note_fields.get(note_id, {})
            terms = self._term_candidates(fields)
            items.append(
                NewCardQueueItem(
                    card_id=card_id,
                    note_id=note_id,
                    due=_int_field(row, "due"),
                    position=0,
                    fields=fields,
                    display_term=terms[0] if terms else "",
                    terms=terms,
                )
            )

        ordered = sorted(items, key=lambda item: (item.due, item.card_id))
        return [
            NewCardQueueItem(
                card_id=item.card_id,
                note_id=item.note_id,
                due=item.due,
                position=index,
                fields=item.fields,
                display_term=item.display_term,
                terms=item.terms,
            )
            for index, item in enumerate(ordered)
        ]

    def _note_fields(self, rows: list[dict]) -> dict[int, dict[str, str]]:
        note_ids = sorted({
            _note_id(row) for row in rows
            if _note_id(row) > 0 and not _fields_from_row(row)
        })
        if not note_ids:
            return {}
        fields_by_note: dict[int, dict[str, str]] = {}
        for note in self.repository.notes_info(note_ids):
            note_id = _int_field(note, "noteId")
            raw_fields = note.get("fields") or {}
            if note_id > 0 and isinstance(raw_fields, dict):
                fields_by_note[note_id] = _flatten_fields(raw_fields)
        return fields_by_note

    def _apply_order(
        self,
        current_order: list[NewCardQueueItem],
        desired_order: list[NewCardQueueItem],
    ) -> tuple[int, tuple[CardDueChange, ...]]:
        due_slots = due_slots_for_order(current_order)
        due_by_card = {
            item.card_id: due_slots[index]
            for index, item in enumerate(desired_order)
            if item.due != due_slots[index]
        }
        if not due_by_card:
            return 0, ()
        due_changes = tuple(
            CardDueChange(
                card_id=item.card_id,
                before=item.due,
                after=due_by_card[item.card_id],
            )
            for item in desired_order
            if item.card_id in due_by_card
        )
        updated = self.repository.set_card_due_values(due_by_card)
        self._verify_due_values(due_by_card)
        return updated, due_changes

    def _verify_due_values(self, due_by_card: dict[int, int]) -> None:
        rows = self.repository.cards_info(list(due_by_card))
        actual_due_by_card = {
            card_id: _int_field(row, "due")
            for row in rows
            if (card_id := _int_field(row, "cardId")) in due_by_card
        }
        mismatches: list[str] = []
        for card_id, expected_due in due_by_card.items():
            actual_due = actual_due_by_card.get(card_id)
            if actual_due is None:
                mismatches.append(f"{card_id}: missing from cardsInfo")
            elif actual_due != expected_due:
                mismatches.append(
                    f"{card_id}: expected due={expected_due}, got due={actual_due}"
                )
            if len(mismatches) >= 5:
                break
        if mismatches:
            raise AnkiConnectError(
                action="cardsInfo",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="card due verification failed: " + "; ".join(mismatches),
                retryable=False,
            )

    def _target_terms(self, target: CardPositionTarget) -> tuple[str, ...]:
        return _unique_terms((*self._term_candidates(target.fields), *target.fallback_terms))

    def _frequency_counts(self, terms: Iterable[str]) -> FrequencyLookupResult:
        unique_terms = sorted({term for term in terms if term})
        counts: dict[str, int] = {}
        for batch_number, batch in enumerate(
            _chunks(unique_terms, MAX_FREQUENCY_TERMS_PER_LOOKUP),
            start=1,
        ):
            result = self.frequency_repository.frequencies(batch)
            if result.unavailable_reason:
                logger.warning(
                    "Frequency-based queue positioning unavailable: "
                    "batch=%d size=%d total_terms=%d",
                    batch_number,
                    len(batch),
                    len(unique_terms),
                )
                return FrequencyLookupResult(
                    counts={},
                    unavailable_reason="frequency lookup unavailable",
                )
            if (
                not result.counts.keys() <= set(batch)
                or any(count < 0 for count in result.counts.values())
            ):
                logger.warning(
                    "Frequency-based queue positioning received an invalid batch: "
                    "batch=%d size=%d total_terms=%d",
                    batch_number,
                    len(batch),
                    len(unique_terms),
                )
                return FrequencyLookupResult(
                    counts={},
                    unavailable_reason="frequency lookup unavailable",
                )
            counts.update(result.counts)
        return FrequencyLookupResult(counts=counts)

    def _term_candidates(self, fields: Mapping[str, str]) -> tuple[str, ...]:
        state_fields = self.card_template.edit_state_fields
        names = (state_fields.primary, state_fields.secondary)
        values = [_clean_text(str(fields.get(name, ""))) for name in names if name]
        return _unique_terms(values)

    def _skipped_result(self, target: CardPositionTarget, action: str, reason: str) -> CardPositioningResult:
        return CardPositioningResult(
            label=target.label,
            card_ids=target.card_ids,
            action=action,
            status="skipped",
            reason=reason,
        )

    def _failed_batch(
        self,
        targets: Iterable[CardPositionTarget],
        action: str,
        exc: AnkiConnectError,
    ) -> QueuePositioningBatch:
        target_list = tuple(targets)
        logger.warning(
            "Anki queue positioning failed: action=%s target_count=%d "
            "provider_operation=%s failure_kind=%s retryable=%s "
            "http_status=%s error_type=%s",
            action,
            len(target_list),
            exc.operation,
            exc.kind.value,
            exc.retryable,
            exc.status_code,
            type(exc).__name__,
        )
        return QueuePositioningBatch(
            results=tuple(
                self._failed_result(target, action)
                for target in target_list
            )
        )

    def _failed_result(
        self,
        target: CardPositionTarget,
        action: str,
    ) -> CardPositioningResult:
        return CardPositioningResult(
            label=target.label,
            card_ids=target.card_ids,
            action=action,
            status="failed",
            reason=POSITIONING_FAILURE_REASON,
        )


def insert_targets_at_position(
    queue: list[NewCardQueueItem],
    target_card_ids: tuple[int, ...],
    position: int,
) -> list[NewCardQueueItem]:
    """Return queue order after moving target cards as one block."""

    target_set = set(target_card_ids)
    target_items = [item for item in queue if item.card_id in target_set]
    remaining = [item for item in queue if item.card_id not in target_set]
    insert_at = min(max(position, 0), len(remaining))
    return [*remaining[:insert_at], *target_items, *remaining[insert_at:]]


def due_slots_for_order(queue: list[NewCardQueueItem]) -> list[int]:
    """Return deterministic due slots for a desired ordering."""

    due_values = [item.due for item in queue]
    if len(set(due_values)) == len(due_values):
        return due_values
    start = min(due_values, default=0)
    return list(range(start, start + len(due_values)))


def _best_frequency(terms: Iterable[str], frequency_by_term: Mapping[str, int]) -> tuple[str, int]:
    best_term = ""
    best_count = 0
    for term in terms:
        count = int(frequency_by_term.get(term, 0))
        if count > best_count or not best_term:
            best_term = term
            best_count = count
    return best_term, best_count


def _first_position(order: list[NewCardQueueItem], target_card_ids: tuple[int, ...]) -> int | None:
    target_set = set(target_card_ids)
    for index, item in enumerate(order):
        if item.card_id in target_set:
            return index
    return None


def _first_target_position(order: list[NewCardQueueItem], target: CardPositionTarget) -> int:
    position = _first_position(order, target.card_ids)
    return position if position is not None else len(order)


def _target_ranks(
    order: list[NewCardQueueItem],
    target_card_ids: tuple[int, ...],
) -> tuple[int, ...]:
    """Return one-based profile ranks for the target cards."""

    target_set = set(target_card_ids)
    return tuple(
        index + 1
        for index, item in enumerate(order)
        if item.card_id in target_set
    )


def _target_current_due_values(
    order: list[NewCardQueueItem],
    target_card_ids: tuple[int, ...],
) -> tuple[int, ...]:
    """Return target raw Anki due values in queue order."""

    target_set = set(target_card_ids)
    return tuple(item.due for item in order if item.card_id in target_set)


def _target_assigned_due_values(
    current_order: list[NewCardQueueItem],
    desired_order: list[NewCardQueueItem],
    target_card_ids: tuple[int, ...],
) -> tuple[int, ...]:
    """Return raw Anki due values assigned to targets in desired order."""

    target_set = set(target_card_ids)
    due_slots = due_slots_for_order(current_order)
    return tuple(
        due_slots[index]
        for index, item in enumerate(desired_order)
        if item.card_id in target_set
    )


def _is_unstudied_new_card(row: Mapping[str, object]) -> bool:
    return (
        _int_field(row, "queue") == 0
        and _int_field(row, "type") == 0
        and _int_field(row, "reps") == 0
    )


def _note_id(row: Mapping[str, object]) -> int:
    return _int_field(row, "note") or _int_field(row, "noteId")


def _int_field(row: Mapping[str, object], field_name: str) -> int:
    value = row.get(field_name)
    if not isinstance(value, (bool, int, float, str)):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _fields_from_row(row: Mapping[str, object]) -> dict[str, str]:
    raw_fields = row.get("fields") or {}
    if not isinstance(raw_fields, dict):
        return {}
    return _flatten_fields(raw_fields)


def _flatten_fields(raw_fields: Mapping[str, object]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for name, value in raw_fields.items():
        if isinstance(value, dict):
            fields[str(name)] = str(value.get("value") or "")
        else:
            fields[str(name)] = str(value or "")
    return fields


def _clean_text(value: str) -> str:
    text = html.unescape(value)
    text = _HTML_TAG_RE.sub("", text)
    return _SPACE_RE.sub(" ", text).strip()


def _unique_terms(values: Iterable[str]) -> tuple[str, ...]:
    terms: list[str] = []
    seen: set[str] = set()
    for value in values:
        term = _clean_text(str(value))
        if not term or term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return tuple(terms)


def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for start in range(0, len(values), max(1, size)):
        yield values[start : start + max(1, size)]
