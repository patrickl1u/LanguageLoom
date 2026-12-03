"""Legacy ownership must consider every eligible source group and reading."""

import unittest

from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    resolve_legacy_families,
)
from anki_builder_app.libs.anki_connect import ExistingNote


class DictionaryCardFamilyTests(unittest.TestCase):
    def test_unnumbered_group_prevents_claiming_its_card_for_a_numbered_group(self):
        legacy = "粥␟␟character␟zhōu"
        scoped = legacy + "␟k1"
        bindings, conflicts = resolve_legacy_families(
            {legacy: ExistingNote(note_id=7, card_ids=[70])},
            (legacy, scoped),
        )
        self.assertEqual(bindings, ())
        self.assertEqual(conflicts, (scoped,))

    def test_exact_scoped_families_win_without_absorbing_legacy_notes(self):
        legacy = "粥␟␟character␟zhōu"
        scopes = (legacy + "␟k1", legacy + "␟k2")
        bindings, conflicts = resolve_legacy_families(
            {
                key: ExistingNote(note_id=index + 1, card_ids=[index + 10])
                for index, key in enumerate((legacy, *scopes))
            },
            scopes,
        )
        self.assertEqual((bindings, conflicts), ((), ()))
