"""Kaikki source families remain distinct at the real unsplit write boundary."""

import unittest
from unittest.mock import patch

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.dictionary_card_families import (
    DictionaryFamilyConflictError,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows
from tests.helpers.selective_workflows import (FakeAnkiClientFactory, FakeRepositorySessions, TERM, _workflow, _ready_preview)


class KaikkiUnsplitTests(unittest.TestCase):
    def test_mixed_numbered_and_unnumbered_groups_keep_preview_without_claiming_a_legacy_card(
        self,
    ):
        rows = zhou_rows()
        rows[1].pop("etymology_number")
        clients = FakeAnkiClientFactory(existing_note_keys=("粥␟␟character␟zhōu",))
        workflow = _workflow(
            language_pack=chinese_language_pack_with_entries(rows),
            client_factory=clients,
        )
        preview = workflow.preview.refresh_card_states(workflow.preview.prepare_add_preview("粥"))
        self.assertTrue(preview.card_state_snapshot.family_conflicts)
        self.assertEqual(preview.card_state_snapshot.family_bindings, ())
        self.assertEqual(len({option.note_key for option in preview.options}), 5)
        self.assertEqual(len(preview.card_state_snapshot.existing_unsplit_cards), 1)
        with self.assertRaises(DictionaryFamilyConflictError):
            workflow.unsplit.upsert_unsplit(
                preview, bundle_pronunciations={}, user_id=123, guild_id=456
            )
        self.assertFalse(
            any(
                call[0] in {"add_notes", "update_note_fields", "delete_notes"}
                for call in clients.client.calls
            )
        )

    def test_legacy_mapping_is_rechecked_against_the_profile_before_saving(self):
        legacy = "粥␟␟character␟zhōu"
        for change in ("scoped-card-added", "legacy-card-deleted"):
            with self.subTest(change=change):
                clients = FakeAnkiClientFactory(existing_note_keys=(legacy,))
                workflow = _workflow(
                    language_pack=chinese_language_pack_with_entries(zhou_rows()[:1]),
                    client_factory=clients,
                )
                preview = workflow.preview.refresh_card_states(workflow.preview.prepare_add_preview("粥"))
                if change == "scoped-card-added":
                    clients.client.fields_by_note[101] = {"NoteKey": legacy + "␟k1"}
                    clients.client.card_ids_by_note[101] = [201]
                    expected_error = DictionaryFamilyConflictError
                else:
                    clients.client.existing_note_keys = ()
                    clients.client.fields_by_note.pop(100)
                    clients.client.card_ids_by_note.pop(100)
                    expected_error = SelectiveCardStateDriftError
                clients.client.calls.clear()
                with self.assertRaises(expected_error):
                    workflow.unsplit.upsert_unsplit(
                        preview, bundle_pronunciations={}, user_id=123, guild_id=456
                    )
                self.assertFalse(
                    any(
                        call[0] in {"add_notes", "update_note_fields", "delete_notes"}
                        for call in clients.client.calls
                    )
                )

    def test_same_reading_groups_save_separately_and_repeat_updates_keep_cards(self):
        clients = FakeAnkiClientFactory()
        workflow = _workflow(
            language_pack=chinese_language_pack_with_entries(zhou_rows()),
            client_factory=clients,
        )
        preview = workflow.preview.refresh_card_states(workflow.preview.prepare_add_preview("粥"))
        preview = workflow.preview.refresh_card_states(
            preview, bundle_pronunciations={1: "zhōu"}
        )
        saved = workflow.unsplit.upsert_unsplit(
            preview, bundle_pronunciations={1: "zhōu"}, user_id=123, guild_id=456
        )
        self.assertEqual(saved.added, 2)
        by_key = {
            fields["NoteKey"]: fields
            for fields in clients.client.fields_by_note.values()
        }
        self.assertEqual(
            set(by_key), {"粥␟␟character␟zhōu␟k1", "粥␟␟character␟zhōu␟k2"}
        )
        self.assertIn("congee", by_key["粥␟␟character␟zhōu␟k1"]["Definition"])
        self.assertIn("to sell", by_key["粥␟␟character␟zhōu␟k2"]["Definition"])
        original_cards = dict(clients.client.card_ids_by_note)
        refreshed = workflow.preview.refresh_card_states(
            workflow.preview.prepare_add_preview("粥"),
            bundle_pronunciations={1: "zhōu"},
        )
        repeated = workflow.unsplit.upsert_unsplit(
            refreshed, bundle_pronunciations={1: "zhōu"}, user_id=123, guild_id=456
        )
        self.assertEqual((repeated.added, repeated.updated), (0, 2))
        self.assertEqual(clients.client.card_ids_by_note, original_cards)

    def test_unambiguous_legacy_update_preserves_key_note_cards_and_suspension(self):
        legacy = "粥␟␟character␟zhōu"
        clients = FakeAnkiClientFactory(existing_note_keys=(legacy,))
        clients.client.suspended_card_ids.add(200)
        workflow = _workflow(
            language_pack=chinese_language_pack_with_entries(zhou_rows()[:1]),
            client_factory=clients,
        )
        preview = workflow.preview.refresh_card_states(workflow.preview.prepare_add_preview("粥"))
        self.assertEqual(
            preview.card_state_snapshot.family_bindings, ((legacy + "␟k1", legacy),)
        )
        self.assertFalse(
            any(call[0] == "update_note_fields" for call in clients.client.calls)
        )
        saved = workflow.unsplit.upsert_unsplit(
            preview, bundle_pronunciations={}, user_id=123, guild_id=456
        )
        self.assertEqual((saved.added, saved.updated), (0, 1))
        self.assertEqual(clients.client.fields_by_note[100]["NoteKey"], legacy)
        self.assertEqual(clients.client.card_ids_by_note, {100: [200]})
        self.assertEqual(clients.client.suspended_card_ids, {200})

    def test_ambiguous_legacy_group_blocks_write_but_another_profile_is_new(self):
        clients = FakeAnkiClientFactory(existing_note_keys=("粥␟␟character␟zhōu",))
        pack = chinese_language_pack_with_entries(zhou_rows())
        workflow = _workflow(language_pack=pack, client_factory=clients)
        preview = workflow.preview.refresh_card_states(workflow.preview.prepare_add_preview("粥"))
        self.assertTrue(preview.card_state_snapshot.family_conflicts)
        with self.assertRaises(DictionaryFamilyConflictError):
            workflow.unsplit.upsert_unsplit(
                preview, bundle_pronunciations={}, user_id=123, guild_id=456
            )
        self.assertFalse(
            any(
                call[0] in {"add_notes", "update_note_fields", "delete_notes"}
                for call in clients.client.calls
            )
        )
        other = _workflow(
            language_pack=pack,
            client_factory=FakeAnkiClientFactory(),
            owner_user_id=321,
        )
        self.assertFalse(
            other.preview.prepare_add_preview("粥").card_state_snapshot.family_conflicts
        )

    def test_custom_definition_changes_only_the_selected_kaikki_group(self):
        workflow = _workflow(
            language_pack=chinese_language_pack_with_entries(zhou_rows())
        )
        original = workflow.preview.prepare_add_preview("粥")
        changed = workflow.preview.apply_custom_definition(
            original,
            DefinitionOverride(
                definition="first custom sense\nsecond custom sense",
                part_of_speech="Character",
            ),
            bundle_index=1,
            bundle_pronunciations={},
        )
        self.assertEqual(changed.options[:3], original.options[:3])
        self.assertTrue(all("␟k2" in option.note_key for option in changed.options[3:]))
        saved = workflow.unsplit.upsert_unsplit(
            changed, bundle_pronunciations={}, user_id=123, guild_id=456
        )
        self.assertEqual(saved.added, 2)
        second = next(
            candidate for candidate in saved.candidates if "␟k2" in candidate.note_key
        )
        self.assertIn("first custom sense", second.fields["Definition"])


class UnsplitAnkiLaneBoundaryTests(unittest.TestCase):
    def test_unsplit_candidate_generation_precedes_anki_session(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        sessions = workflow.unsplit.repository_sessions
        self.assertIsInstance(sessions, FakeRepositorySessions)
        prior_open_count = sessions.open_count

        def build_without_session(*_args, **_kwargs):
            self.assertEqual(sessions.open_count, prior_open_count)
            return []

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_unsplit."
            "build_candidates_from_bundles",
            side_effect=build_without_session,
        ):
            workflow.unsplit.upsert_unsplit(
                preview,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(sessions.open_count, prior_open_count + 1)
