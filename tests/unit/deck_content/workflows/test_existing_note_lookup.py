"""Tests for bounded interactive NoteKey-family lookup."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
    equivalent_base_note_keys,
)
from anki_builder_app.deck_content.workflows.existing_note_lookup import (
    find_existing_note_families,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
)
from anki_builder_app.libs.anki_connect import ExistingNote


class ExistingNoteLookupTests(unittest.TestCase):
    def test_expands_legacy_aliases_and_strict_family_prefixes(self) -> None:
        repository = _RecordingRepository()
        base_key = build_base_note_key(
            trad="\u6e2c\u8a66",
            simp="\u6d4b\u8bd5",
            pos_key="verb",
            pinyin="ce4 shi4",
        )

        result = find_existing_note_families(
            repository,
            (build_sense_note_key(base_key, 2),),
        )

        self.assertEqual(result, repository.result)
        self.assertEqual(len(repository.calls), 1)
        note_keys, prefixes, deck_name = repository.calls[0]
        self.assertEqual(deck_name, "Deck")
        equivalent_bases = equivalent_base_note_keys(base_key)
        for equivalent_base in equivalent_bases:
            self.assertIn(equivalent_base, note_keys)
            self.assertIn(build_sense_note_key(equivalent_base, 2), note_keys)
            self.assertIn(f"{equivalent_base}\u241fs", prefixes)

    def test_snapshot_families_are_rechecked_even_without_write_candidates(self) -> None:
        repository = _RecordingRepository()
        base_key = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                SelectiveCardStateEntry(
                    note_key=build_sense_note_key(base_key, 1),
                    label="Noun sense 1",
                    card_state=SelectiveCardState.NEW,
                ),
            ),
        )

        find_existing_note_families(repository, (), snapshot=snapshot)

        note_keys, prefixes, _deck_name = repository.calls[0]
        self.assertIn(build_sense_note_key(base_key, 1), note_keys)
        self.assertIn(f"{base_key}\u241fs", prefixes)


class _RecordingRepository:
    def __init__(self) -> None:
        self.profile = SimpleNamespace(
            resolved_lookup_deck_name="Deck",
            deck_name="Deck",
        )
        self.result = {"persisted": ExistingNote(note_id=7, card_ids=[70])}
        self.calls: list[tuple[tuple[str, ...], tuple[str, ...], str]] = []

    def find_existing_notes(
        self,
        *,
        note_keys,
        note_key_prefixes,
        deck_name,
    ) -> dict[str, ExistingNote]:
        self.calls.append(
            (tuple(note_keys), tuple(note_key_prefixes), deck_name)
        )
        return dict(self.result)


if __name__ == "__main__":
    unittest.main()
