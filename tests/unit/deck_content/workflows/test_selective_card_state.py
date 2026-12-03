"""Tests for selective preview identity checks at the write boundary."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
    ensure_unique_note_key_identities,
    validate_card_state_snapshot,
)
from anki_builder_app.libs.anki_connect import ExistingNote
from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    DictionaryFamilyConflictError,
)


class SelectiveCardStateTests(unittest.TestCase):
    """Exercise stale-preview and alias collision rejection."""

    def test_unknown_target_can_only_proceed_if_authoritative_index_proves_new(self) -> None:
        key = _base_key()
        repository = Mock()
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(SelectiveCardStateEntry(key, "Verb family", SelectiveCardState.UNKNOWN),),
            status=SelectiveCardStatus.PENDING,
        )
        self.assertFalse(snapshot.has_existing_cards)
        validate_card_state_snapshot(repository, {}, snapshot)
        for card_ids in ([], [70]):
            with self.subTest(card_ids=card_ids), self.assertRaises(SelectiveCardStateDriftError):
                validate_card_state_snapshot(
                    repository, {key: ExistingNote(note_id=7, card_ids=card_ids)}, snapshot
                )
        repository.card_suspension_states.assert_not_called()

    def test_unknown_empty_snapshot_does_not_bypass_save_validation(self) -> None:
        for status in (SelectiveCardStatus.PENDING, SelectiveCardStatus.UNAVAILABLE):
            with self.subTest(status=status), self.assertRaisesRegex(AnkiConflictError, "not been checked"):
                validate_card_state_snapshot(Mock(), {}, SelectiveCardStateSnapshot(status=status))

    def test_unknown_family_cannot_bypass_legacy_or_unrepresented_sibling_checks(self) -> None:
        key = _base_key()
        repository = Mock()
        for expected, existing, error in (
            (key + "␟k1", key, DictionaryFamilyConflictError),
            (key, build_sense_note_key(key, 3), SelectiveCardStateDriftError),
        ):
            with self.subTest(existing=existing), self.assertRaises(error):
                validate_card_state_snapshot(repository, {
                    existing: ExistingNote(note_id=7, card_ids=[70]),
                }, SelectiveCardStateSnapshot(
                    unsplit_cards=(SelectiveCardStateEntry(expected, "Verb family", SelectiveCardState.UNKNOWN),),
                    status=SelectiveCardStatus.UNAVAILABLE,
                ))
        repository.card_suspension_states.assert_not_called()

    def test_legacy_mapping_rejects_a_competing_scoped_card_before_writes(self) -> None:
        legacy = _base_key()
        scoped = legacy + "␟k1"
        repository = Mock()
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(SelectiveCardStateEntry(
                legacy, "Verb family", SelectiveCardState.EXISTING_UNSUSPENDED,
                note_id=7,
            ),),
            family_bindings=((scoped, legacy),),
        )
        with self.assertRaises(DictionaryFamilyConflictError):
            validate_card_state_snapshot(repository, {
                legacy: ExistingNote(note_id=7, card_ids=[70]),
                scoped: ExistingNote(note_id=8, card_ids=[80]),
            }, snapshot)
        repository.card_suspension_states.assert_not_called()

    def test_new_scoped_card_rejects_a_legacy_card_added_after_preview(self) -> None:
        legacy = _base_key()
        repository = Mock()
        snapshot = SelectiveCardStateSnapshot(unsplit_cards=(
            SelectiveCardStateEntry(legacy + "␟k1", "Verb family", SelectiveCardState.NEW),
        ))
        with self.assertRaises(DictionaryFamilyConflictError):
            validate_card_state_snapshot(repository, {
                legacy: ExistingNote(note_id=7, card_ids=[70]),
            }, snapshot)
        repository.card_suspension_states.assert_not_called()

    def test_existing_snapshot_requires_the_same_note_and_card_state(self) -> None:
        key = _base_key()
        repository = Mock()
        repository.card_suspension_states.return_value = {80: False}
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key=key,
                    label="Verb family",
                    card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                    note_id=7,
                ),
            )
        )

        with self.assertRaisesRegex(AnkiConflictError, "different note 8"):
            validate_card_state_snapshot(
                repository,
                {key: ExistingNote(note_id=8, card_ids=[80])},
                snapshot,
            )

    def test_snapshot_rejects_suspension_state_drift(self) -> None:
        key = _base_key()
        repository = Mock()
        repository.card_suspension_states.return_value = {70: True}
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key=key,
                    label="Verb family",
                    card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                    note_id=7,
                ),
            )
        )

        with self.assertRaisesRegex(
            AnkiConflictError,
            "expected existing_unsuspended, found existing_suspended",
        ):
            validate_card_state_snapshot(
                repository,
                {key: ExistingNote(note_id=7, card_ids=[70])},
                snapshot,
            )

    def test_deleted_existing_note_is_typed_as_refreshable_drift(self) -> None:
        key = _base_key()
        repository = Mock()
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key=key,
                    label="Verb family",
                    card_state=SelectiveCardState.EXISTING_NO_CARDS,
                    note_id=7,
                ),
            )
        )

        with self.assertRaises(SelectiveCardStateDriftError) as raised:
            validate_card_state_snapshot(repository, {}, snapshot)

        self.assertTrue(raised.exception.existing_note_was_deleted)
        repository.card_suspension_states.assert_not_called()

    def test_snapshot_rejects_a_new_unrepresented_family_sibling(self) -> None:
        base_key = _base_key()
        target_key = build_sense_note_key(base_key, 1)
        concurrent_key = build_sense_note_key(base_key, 3)
        repository = Mock()
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                SelectiveCardStateEntry(
                    note_key=target_key,
                    label="Verb sense 1",
                    card_state=SelectiveCardState.NEW,
                ),
            ),
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key=base_key,
                    label="Verb family",
                    card_state=SelectiveCardState.NEW,
                ),
            ),
        )

        with self.assertRaisesRegex(
            SelectiveCardStateDriftError,
            "unexpected family note",
        ):
            validate_card_state_snapshot(
                repository,
                {concurrent_key: ExistingNote(note_id=9, card_ids=[90])},
                snapshot,
            )

        repository.card_suspension_states.assert_not_called()

    def test_candidate_aliases_share_one_canonical_identity(self) -> None:
        canonical = _base_key()
        legacy = NOTE_KEY_SEPARATOR.join(
            ("\u8a5e", "", "proper_noun", "ci2")
        )

        with self.assertRaisesRegex(AnkiConflictError, "duplicate note identity"):
            ensure_unique_note_key_identities(
                (canonical, legacy),
                context="generated candidates",
            )


def _base_key() -> str:
    return build_base_note_key(
        trad="\u8a5e",
        simp="\u8a5e",
        pos_key="proper-noun",
        pinyin="ci2",
    )


if __name__ == "__main__":
    unittest.main()
