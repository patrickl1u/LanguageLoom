"""Pre-write identity checks for selective card-state previews."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.schema import legacy_note_key, note_key_etymology
from anki_builder_app.deck_content.sense_split import (
    canonical_note_key_identity,
    matching_note_keys,
    split_family_base_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
)
from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    DictionaryFamilyConflictError,
    FAMILY_CONFLICT_MESSAGE,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository, ExistingNote


class SelectiveCardStateReviewRequiredError(AnkiConflictError):
    """Card targets need an authoritative refresh and another explicit save."""


class SelectiveCardStateDriftError(SelectiveCardStateReviewRequiredError):
    """Typed preview drift that can be safely refreshed before any write."""

    def __init__(self, entry: SelectiveCardStateEntry, current: str) -> None:
        super().__init__(
            f"{entry.label} changed after preview: expected "
            f"{entry.card_state.value}, found {current}; reload and try again"
        )
        self.entry = entry
        self.current = current

    @property
    def existing_note_was_deleted(self) -> bool:
        return self.entry.card_state.exists and self.current == "no note"


def ensure_unique_note_key_identities(
    note_keys: Iterable[str],
    *,
    context: str,
) -> None:
    """Reject two write payloads that resolve to the same stable identity."""

    seen: dict[str, str] = {}
    for note_key in note_keys:
        identity = canonical_note_key_identity(note_key)
        previous = seen.get(identity)
        if previous is not None:
            raise AnkiConflictError(
                f"{context} contains duplicate note identity {note_key!r} "
                f"(also represented by {previous!r}); reload and try again"
            )
        seen[identity] = note_key


def validate_card_state_snapshot(
    repository: AnkiNoteRepository,
    existing_index: Mapping[str, ExistingNote],
    snapshot: SelectiveCardStateSnapshot,
    *,
    rebuild_source_note_id: int | None = None,
) -> None:
    """Reject any identity, existence, or displayed-state drift since preview."""

    if snapshot.family_conflicts:
        raise DictionaryFamilyConflictError(FAMILY_CONFLICT_MESSAGE)
    stored_bases = {
        canonical_note_key_identity(split_family_base_key(key))
        for key in existing_index
    }
    for source, _destination in snapshot.family_bindings:
        if canonical_note_key_identity(source) in stored_bases:
            raise DictionaryFamilyConflictError(
                "Dictionary family changed after preview; reload before saving."
            )
    entries = (*snapshot.split_cards, *snapshot.unsplit_cards)
    for entry in entries:
        if (
            entry.card_state in {SelectiveCardState.NEW, SelectiveCardState.UNKNOWN}
            and note_key_etymology(entry.note_key)
        ):
            legacy_base = canonical_note_key_identity(
                legacy_note_key(split_family_base_key(entry.note_key))
            )
            if legacy_base in stored_bases:
                source_ids = {
                    note.note_id for key, note in existing_index.items()
                    if canonical_note_key_identity(split_family_base_key(key))
                    == legacy_base
                }
                # Only explicit rebuild owners supply the revision-bound source.
                # Other legacy siblings stay represented and must survive unchanged.
                if rebuild_source_note_id not in source_ids:
                    raise DictionaryFamilyConflictError(FAMILY_CONFLICT_MESSAGE)
    if not entries:
        if snapshot.status is not SelectiveCardStatus.READY:
            raise SelectiveCardStateReviewRequiredError(
                "Card targets have not been checked; refresh before saving."
            )
        return

    expected_by_identity = {
        canonical_note_key_identity(entry.note_key): entry for entry in entries
    }
    family_identities = {
        canonical_note_key_identity(split_family_base_key(entry.note_key))
        for entry in entries
    }
    entry_by_family_identity = {
        canonical_note_key_identity(split_family_base_key(entry.note_key)): entry
        for entry in entries
    }
    for note_key in existing_index:
        family_identity = canonical_note_key_identity(
            split_family_base_key(note_key)
        )
        identity = canonical_note_key_identity(note_key)
        if (
            family_identity in family_identities
            and identity not in expected_by_identity
        ):
            raise SelectiveCardStateDriftError(
                entry_by_family_identity[family_identity],
                f"unexpected family note {note_key!r}",
            )

    resolved: list[tuple[SelectiveCardStateEntry, ExistingNote | None]] = []
    card_ids: set[int] = set()
    for entry in entries:
        matching_keys = matching_note_keys(existing_index, (entry.note_key,))
        matches = {
            existing_index[key].note_id: existing_index[key]
            for key in matching_keys
        }
        if len(matches) > 1:
            raise AnkiConflictError(
                "multiple existing Anki notes match preview identity "
                f"{entry.note_key!r}; resolve the duplicate notes before retrying"
            )
        existing = next(iter(matches.values()), None)
        if entry.card_state in {SelectiveCardState.NEW, SelectiveCardState.UNKNOWN}:
            if existing is not None:
                raise _snapshot_drift(entry, "an existing note")
        elif existing is None:
            raise _snapshot_drift(entry, "no note")
        elif entry.note_id is not None and existing.note_id != entry.note_id:
            raise _snapshot_drift(entry, f"different note {existing.note_id}")
        if existing is not None:
            card_ids.update(existing.card_ids)
        resolved.append((entry, existing))

    suspension_states = (
        repository.card_suspension_states(sorted(card_ids)) if card_ids else {}
    )
    for entry, existing in resolved:
        current_state = _card_state(existing, suspension_states)
        if (
            entry.card_state is SelectiveCardState.UNKNOWN
            and current_state is SelectiveCardState.NEW
        ):
            # Save has now checked this exact target against the authoritative
            # post-sync index. No existing target is silently approved here.
            continue
        if current_state is not entry.card_state:
            raise _snapshot_drift(entry, current_state.value)


def _card_state(
    existing: ExistingNote | None,
    suspension_states: Mapping[int, bool],
) -> SelectiveCardState:
    if existing is None:
        return SelectiveCardState.NEW
    card_ids = tuple(dict.fromkeys(existing.card_ids))
    if not card_ids:
        return SelectiveCardState.EXISTING_NO_CARDS
    if any(card_id not in suspension_states for card_id in card_ids):
        raise AnkiConflictError(
            "the selective card suspension snapshot is incomplete; reload and try again"
        )
    states = tuple(suspension_states[card_id] for card_id in card_ids)
    if all(states):
        return SelectiveCardState.EXISTING_SUSPENDED
    if any(states):
        return SelectiveCardState.EXISTING_MIXED
    return SelectiveCardState.EXISTING_UNSUSPENDED


def _snapshot_drift(
    entry: SelectiveCardStateEntry,
    current: str,
) -> AnkiConflictError:
    return SelectiveCardStateDriftError(entry, current)
