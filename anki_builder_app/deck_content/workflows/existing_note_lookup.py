"""Bounded NoteKey-family lookup for interactive card workflows."""

from __future__ import annotations

from collections.abc import Iterable

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.schema import NOTE_KEY_SEPARATOR, legacy_note_key, note_key_etymology
from anki_builder_app.deck_content.sense_split import (
    equivalent_base_note_keys,
    equivalent_sense_note_keys,
    split_family_base_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardStateSnapshot,
)
from anki_builder_app.libs.anki_connect import AnkiNoteRepository, ExistingNote


def find_existing_note_families(
    repository: AnkiNoteRepository,
    note_keys: Iterable[str],
    *,
    snapshot: SelectiveCardStateSnapshot | None = None,
) -> dict[str, ExistingNote]:
    """Load only requested identities and every strict sibling in their families."""

    requested = [
        value
        for raw in note_keys
        if (value := str(raw or "").strip())
    ]
    if snapshot is not None:
        requested.extend(source for source, _destination in snapshot.family_bindings)
        requested.extend(
            entry.note_key
            for entry in (*snapshot.split_cards, *snapshot.unsplit_cards)
            if entry.note_key.strip()
        )

    requested.extend(legacy_note_key(key) for key in tuple(requested) if note_key_etymology(key))
    exact: list[str] = []
    prefixes: list[str] = []
    represented_bases: set[str] = set()
    for note_key in dict.fromkeys(requested):
        exact.extend(equivalent_sense_note_keys(note_key))
        base = split_family_base_key(note_key)
        for equivalent_base in equivalent_base_note_keys(base):
            if equivalent_base in represented_bases:
                continue
            represented_bases.add(equivalent_base)
            exact.append(equivalent_base)
            prefixes.append(
                NOTE_KEY_SEPARATOR.join((equivalent_base, "s"))
            )
    exact_keys = tuple(dict.fromkeys(exact))
    family_prefixes = tuple(dict.fromkeys(prefixes))
    deck_names = tuple(
        dict.fromkeys(
            (
                repository.profile.resolved_lookup_deck_name,
                repository.profile.deck_name,
            )
        )
    )
    merged: dict[str, ExistingNote] = {}
    for deck_name in deck_names:
        for note_key, existing in repository.find_existing_notes(
            note_keys=exact_keys,
            note_key_prefixes=family_prefixes,
            deck_name=deck_name,
        ).items():
            previous = merged.get(note_key)
            if previous is not None and previous.note_id != existing.note_id:
                raise AnkiConflictError(
                    "multiple existing Anki notes match equivalent note keys for "
                    f"{note_key!r}; resolve the duplicate notes before retrying"
                )
            merged[note_key] = existing
    return merged
