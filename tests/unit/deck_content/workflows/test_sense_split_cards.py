"""Tests for reviewed sense-split card persistence."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.models import (
    GeneratedNoteCandidate,
    QueuePositioningBatch,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostconditionFormatError,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    MutationRecoveryRequiredError,
    PostWriteSyncState,
)
from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
    SplitCandidateBuild,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.libs.anki_connect import ExistingNote
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows
from tests.helpers.selective_workflows import FakeAnkiClientFactory, TERM, MissingDefinitionLanguagePack, FakeDefinitionLookupProvider, _definition_lookup_result, _workflow as selective_workflow
from anki_builder_app.deck_content.workflows.selective_add_models import custom_selective_example_candidate
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition, AutoSplitSenseDispositionEntry,
)
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.selective_card_state import SelectiveCardStateReviewRequiredError


class SenseSplitCardWorkflowTests(unittest.TestCase):
    """Exercise equivalent-key safety at the reviewed write boundary."""

    def test_pending_manual_and_auto_split_validate_before_any_existing_family_write(self):
        probe = selective_workflow().preview.build_preview(TERM)
        key = probe.options[0].note_key
        for automatic in (False, True):
            for existing in (False, True):
                with self.subTest(automatic=automatic, existing=existing):
                    clients = FakeAnkiClientFactory(existing_note_keys=(key,) if existing else ())
                    workflow = selective_workflow(client_factory=clients, owner_user_id=123)
                    preview = workflow.preview.build_preview(TERM)
                    examples = {option.option_id: custom_selective_example_candidate(option.option_id, f"Synthetic sentence {option.sense_index}") for option in preview.options}

                    def save(automatic=automatic, workflow=workflow, preview=preview, examples=examples):
                        if automatic:
                            return workflow.split.upsert_auto_split_selection(
                                preview, examples,
                                dispositions=tuple(AutoSplitSenseDispositionEntry(option.option_id, AutoSplitSenseDisposition.ACTIVE) for option in preview.options),
                                user_id=123, guild_id=None,
                            )
                        return workflow.split.upsert_split_selection(preview, examples, user_id=123, guild_id=None)

                    if existing:
                        with self.assertRaises(SelectiveCardStateReviewRequiredError):
                            save()
                        self.assertFalse(any(call[0] in {"add_notes", "update_note_fields"} for call in clients.client.calls))
                    else:
                        self.assertEqual(save().added, 2)
                        self.assertEqual(sum(call[0] == "add_notes" for call in clients.client.calls), 1)

    def test_pending_single_definition_saves_verify_new_targets_and_review_existing(self):
        for lookup in (False, True):
            for existing in (False, True):
                with self.subTest(lookup=lookup, existing=existing):
                    def enrich(workflow, lookup=lookup):
                        draft = workflow.preview.build_preview(TERM)
                        if lookup:
                            return workflow.preview.lookup_definition(draft, bundle_pronunciations={})
                        return workflow.preview.apply_custom_definition(
                            draft, DefinitionOverride("Synthetic custom definition", part_of_speech="Noun"),
                            bundle_index=None, bundle_pronunciations={},
                        )

                    def workflow_for(clients):
                        return selective_workflow(
                            language_pack=MissingDefinitionLanguagePack(), client_factory=clients,
                            definition_lookup_provider=FakeDefinitionLookupProvider(_definition_lookup_result()),
                        )

                    key = enrich(workflow_for(FakeAnkiClientFactory())).card_state_snapshot.unsplit_cards[0].note_key
                    clients = FakeAnkiClientFactory(existing_note_keys=(key,) if existing else ())
                    workflow = workflow_for(clients)
                    preview = enrich(workflow)
                    save = workflow.split.upsert_definition_lookup if lookup else workflow.split.upsert_definition_override
                    if existing:
                        with self.assertRaises(SelectiveCardStateReviewRequiredError):
                            save(preview, bundle_pronunciations={}, user_id=123, guild_id=None)
                        self.assertFalse(any(call[0] in {"add_notes", "update_note_fields"} for call in clients.client.calls))
                        preview = workflow.preview.refresh_card_states(preview)
                    result = save(preview, bundle_pronunciations={}, user_id=123, guild_id=None)
                    self.assertEqual((result.added, result.updated), (0, 1) if existing else (1, 0))

    def test_auto_split_keeps_active_and_suspended_etymology_cards_separate(self):
        clients = FakeAnkiClientFactory()
        workflow = selective_workflow(
            language_pack=chinese_language_pack_with_entries(zhou_rows()),
            client_factory=clients, owner_user_id=123,
        )
        original = workflow.preview.prepare_add_preview("粥")
        preview = workflow.preview.refresh_card_states(
            original, sense_pronunciations={option.option_id: "zhōu" for option in original.options},
        )
        dispositions = tuple(
            AutoSplitSenseDispositionEntry(
                option.option_id,
                AutoSplitSenseDisposition.ACTIVE if option.option_id == "b0:s1"
                else AutoSplitSenseDisposition.SUSPEND if option.option_id == "b1:s1"
                else AutoSplitSenseDisposition.OMIT,
                None if option.option_id == "b0:s1" else AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
            )
            for option in preview.options
        )
        saved = workflow.split.upsert_auto_split_selection(
            preview, {"b0:s1": custom_selective_example_candidate("b0:s1", "我喝粥。")},
            dispositions=dispositions, user_id=123, guild_id=456,
        )
        self.assertEqual((saved.added, saved.suspended), (2, 1))
        by_key = {fields["NoteKey"]: note_id for note_id, fields in clients.client.fields_by_note.items()}
        active = by_key["粥␟␟character␟zhōu␟k1␟s1"]
        suspended = by_key["粥␟␟character␟zhōu␟k2␟s1"]
        self.assertNotEqual(active, suspended)
        self.assertFalse(set(clients.client.card_ids_by_note[active]) & clients.client.suspended_card_ids)
        self.assertTrue(set(clients.client.card_ids_by_note[suspended]) <= clients.client.suspended_card_ids)
        self.assertIn("to sell", clients.client.fields_by_note[suspended]["Definition"])

    def test_kaikki_same_reading_split_senses_save_as_different_cards(self):
        clients = FakeAnkiClientFactory()
        workflow = selective_workflow(language_pack=chinese_language_pack_with_entries(zhou_rows()), client_factory=clients)
        preview = workflow.preview.prepare_add_preview("粥")
        readings = {option.option_id: "zhōu" for option in preview.options}
        preview = workflow.preview.refresh_card_states(preview, sense_pronunciations=readings)
        examples = {key: custom_selective_example_candidate(key, "我喝粥。") for key in ("b0:s1", "b1:s1")}
        saved = workflow.split.upsert_split_selection(preview, examples, user_id=123, guild_id=456)
        self.assertEqual(saved.added, 2)
        self.assertEqual({candidate.note_key for candidate in saved.candidates}, {
            "粥␟␟character␟zhōu␟k1␟s1", "粥␟␟character␟zhōu␟k2␟s1",
        })

    def test_explicit_rebuild_resolves_legacy_group_and_preserves_card(self):
        legacy = "粥␟␟character␟zhōu"
        clients = FakeAnkiClientFactory(existing_note_keys=(legacy,))
        workflow = selective_workflow(language_pack=chinese_language_pack_with_entries(zhou_rows()), client_factory=clients)
        fields = {"NoteKey": legacy, "Traditional": "粥", "Simplified": "", "POS": "Character", "Pinyin": "zhōu"}
        clients.client.fields_by_note[100] = fields
        state = NoteEditState(note_id=100, note_key=legacy, fields=fields,
                              template_id=ChineseVocabTemplate().template_id,
                              revision=workflow.repository.note_revision(100))
        preview = workflow.preview.build_rebuild_preview(state)
        preview = workflow.preview.refresh_card_states(
            preview, sense_pronunciations={"b1:s1": "zhōu"},
        )
        self.assertFalse(preview.card_state_snapshot.family_conflicts)
        saved = workflow.split.migrate_unsplit_rebuild_selection(
            state, preview, {"b1:s1": custom_selective_example_candidate("b1:s1", "我喝粥。")},
            preserve_option_id="b1:s1", user_id=123, guild_id=456,
        )
        self.assertEqual((saved.added, saved.updated), (0, 1))
        self.assertEqual(clients.client.card_ids_by_note[100], [200])
        self.assertEqual(clients.client.fields_by_note[100]["NoteKey"], "粥␟␟character␟zhōu␟k2␟s1")

    def test_legacy_split_resolution_preserves_siblings_and_rejects_an_occupied_sense(self):
        keys = ("粥␟␟character␟zhōu␟s1", "粥␟␟character␟zhōu␟s2")
        clients = FakeAnkiClientFactory(existing_note_keys=keys)
        workflow = selective_workflow(
            language_pack=chinese_language_pack_with_entries(zhou_rows()), client_factory=clients,
        )
        for index, key in enumerate(keys):
            clients.client.fields_by_note[100 + index] = {
                "NoteKey": key, "Traditional": "粥", "Simplified": "", "POS": "Character",
                "Pinyin": "zhōu", "Definition": ("congee", "weak")[index],
            }
        clients.client.suspended_card_ids.add(201)
        for index in range(2):
            note_id = 100 + index
            state = NoteEditState(
                note_id=note_id, note_key=keys[index], fields=dict(clients.client.fields_by_note[note_id]),
                template_id=ChineseVocabTemplate().template_id, revision=workflow.repository.note_revision(note_id),
            )
            preview = workflow.preview.build_rebuild_preview(state)
            clients.client.existing_note_keys = ()
            other_id = 101 if index == 0 else 100
            other_fields = dict(clients.client.fields_by_note[other_id])
            if index == 1:
                clients.client.calls.clear()
                with self.assertRaises(AnkiConflictError):
                    workflow.split.migrate_unsplit_rebuild_selection(
                        state, preview, {"b0:s1": custom_selective_example_candidate("b0:s1", "我喝粥。")},
                        preserve_option_id="b0:s1", user_id=123, guild_id=456,
                    )
                self.assertFalse(any(call[0] in {"add_notes", "update_note_fields", "delete_notes"} for call in clients.client.calls))
            option_id = f"b0:s{index + 1}"
            saved = workflow.split.migrate_unsplit_rebuild_selection(
                state, preview, {option_id: custom_selective_example_candidate(option_id, "我喝粥。")},
                preserve_option_id=option_id, user_id=123, guild_id=456,
            )
            self.assertEqual((saved.added, saved.updated), (0, 1))
            self.assertEqual(clients.client.fields_by_note[note_id]["NoteKey"], f"粥␟␟character␟zhōu␟k1␟s{index + 1}")
            self.assertEqual(clients.client.fields_by_note[other_id], other_fields)
            self.assertEqual(clients.client.card_ids_by_note, {100: [200], 101: [201]})
            self.assertEqual(clients.client.suspended_card_ids, {201})

    def test_definition_add_updates_a_legacy_equivalent_unsplit_note(self) -> None:
        canonical_key, legacy_key = _equivalent_keys()
        repository = _repository_with_index(
            {legacy_key: ExistingNote(note_id=7, card_ids=[70])}
        )
        workflow, positioning_service, coordinator = _workflow(repository)
        candidate = _candidate(canonical_key)

        with patch.object(
            SenseSplitCardWorkflow,
            "_build_definition_lookup_candidate",
            return_value=candidate,
        ):
            summary = workflow.upsert_definition_lookup(
                _definition_preview(),
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        repository.update_note_fields.assert_called_once_with(7, candidate.fields)
        repository.build_add_note_payload.assert_not_called()
        positioning_service.move_to_position.assert_called_once()
        self.assertEqual(
            [
                target.note_id
                for target in coordinator.completed_postcondition.targets
            ],
            [7],
        )

    def test_receipt_format_failure_after_write_blocks_the_armed_mutation(
        self,
    ) -> None:
        canonical_key, _legacy_key = _equivalent_keys()
        repository = _repository_with_index(
            {canonical_key: ExistingNote(note_id=7, card_ids=[70])}
        )
        workflow, _positioning_service, coordinator = _workflow(repository)
        candidate = _candidate(canonical_key)

        with (
            patch.object(
                SenseSplitCardWorkflow,
                "_build_definition_lookup_candidate",
                return_value=candidate,
            ),
            patch(
                "anki_builder_app.deck_content.workflows.sense_split_cards."
                "build_note_cards_postcondition",
                side_effect=MutationPostconditionFormatError("malformed receipt"),
            ),
            self.assertRaises(MutationRecoveryRequiredError) as raised,
        ):
            workflow.upsert_definition_lookup(
                _definition_preview(),
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        repository.update_note_fields.assert_called_once_with(7, candidate.fields)
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertIs(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )

    def test_definition_add_rejects_ambiguous_equivalent_notes_before_write(
        self,
    ) -> None:
        canonical_key, legacy_key = _equivalent_keys()
        repository = _repository_with_index(
            {
                canonical_key: ExistingNote(note_id=7, card_ids=[70]),
                legacy_key: ExistingNote(note_id=8, card_ids=[80]),
            }
        )
        workflow, _positioning_service, coordinator = _workflow(repository)

        with (
            patch.object(
                SenseSplitCardWorkflow,
                "_build_definition_lookup_candidate",
                return_value=_candidate(canonical_key),
            ),
            self.assertRaisesRegex(
                AnkiConflictError,
                "multiple existing Anki notes match equivalent note keys",
            ),
        ):
            workflow.upsert_definition_lookup(
                _definition_preview(),
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()
        repository.sync_full.assert_called_once_with()

    def test_definition_add_still_rejects_a_strict_split_sibling(self) -> None:
        canonical_key, legacy_key = _equivalent_keys()
        repository = _repository_with_index(
            {
                legacy_key: ExistingNote(note_id=7, card_ids=[70]),
                build_sense_note_key(legacy_key, 1): ExistingNote(
                    note_id=8,
                    card_ids=[80],
                ),
            }
        )
        workflow, positioning_service, coordinator = _workflow(repository)

        with patch.object(
            SenseSplitCardWorkflow,
            "_build_definition_lookup_candidate",
            return_value=_candidate(canonical_key),
        ):
            summary = workflow.upsert_definition_lookup(
                _definition_preview(),
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 0)
        self.assertEqual(summary.rejected, 1)
        self.assertIn("split siblings already exist", summary.messages[0])
        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.add_notes.assert_not_called()
        positioning_service.move_to_position.assert_not_called()

    def test_definition_recreate_requires_explicit_cardless_target(self) -> None:
        canonical_key, _legacy_key = _equivalent_keys()
        repository = _repository_with_index(
            {canonical_key: ExistingNote(note_id=7, card_ids=[])}
        )
        workflow, positioning_service, coordinator = _workflow(repository)
        candidate = _candidate(canonical_key)
        preview = _definition_preview(
            SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key=canonical_key,
                        label="Noun family",
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                        note_id=7,
                    ),
                )
            )
        )

        with (
            patch.object(
                SenseSplitCardWorkflow,
                "_build_definition_lookup_candidate",
                return_value=candidate,
            ),
            self.assertRaisesRegex(AnkiConflictError, "use Recreate Card"),
        ):
            workflow.upsert_definition_lookup(
                preview,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.ensure_note_cards.assert_not_called()

        repository.ensure_note_cards.return_value = [701]
        with patch.object(
            SenseSplitCardWorkflow,
            "_build_definition_lookup_candidate",
            return_value=candidate,
        ):
            summary = workflow.upsert_definition_lookup(
                preview,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
                recreate_missing_cards=True,
            )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        repository.ensure_note_cards.assert_called_once_with(7, canonical_key)
        repository.add_notes.assert_not_called()
        repository.delete_notes.assert_not_called()
        positioning_service.move_to_position.assert_called_once()

    def test_selected_split_recreates_only_the_pinned_cardless_note(self) -> None:
        base_key, _legacy_key = _equivalent_keys()
        sense_key = build_sense_note_key(base_key, 1)
        candidate = _candidate(sense_key)
        repository = _repository_with_index(
            {sense_key: ExistingNote(note_id=9, card_ids=[])}
        )
        repository.ensure_note_cards.return_value = [901]
        workflow, positioning_service, coordinator = _workflow(repository)
        preview = Mock(
            term="\u540c",
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    SelectiveCardStateEntry(
                        note_key=sense_key,
                        label="Noun sense 1",
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                        note_id=9,
                    ),
                ),
            ),
        )

        summary = workflow._persist_split_selection(
            preview,
            [
                SplitCandidateBuild(
                    candidate=candidate,
                    base_note_key=base_key,
                    option_id="b0:s1",
                )
            ],
            repository=repository,
            positioning_service=positioning_service,
            recreate_missing_cards=True,
        )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        repository.ensure_note_cards.assert_called_once_with(9, sense_key)
        repository.add_notes.assert_not_called()
        repository.delete_notes.assert_not_called()
        positioning_service.move_to_position.assert_called_once()
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(
            [
                target.note_id
                for target in coordinator.completed_postcondition.targets
            ],
            [9],
        )

    def test_rebuild_rejects_a_second_existing_unsplit_family_before_write(
        self,
    ) -> None:
        source_base = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="verb",
            pinyin="tong2",
        )
        other_base = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        source = ExistingNote(note_id=7, card_ids=[70])
        other = ExistingNote(note_id=8, card_ids=[80])
        repository = _repository_with_index(
            {source_base: source, other_base: other}
        )
        repository.card_suspension_states.return_value = {
            70: False,
            80: False,
        }
        workflow, positioning_service, coordinator = _workflow(repository)
        source_build = SplitCandidateBuild(
            candidate=_candidate(build_sense_note_key(source_base, 1)),
            base_note_key=source_base,
            option_id="source",
        )
        other_build = SplitCandidateBuild(
            candidate=_candidate(build_sense_note_key(other_base, 1)),
            base_note_key=other_base,
            option_id="other",
        )
        preview = Mock(
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    SelectiveCardStateEntry(
                        note_key=source_build.candidate.note_key,
                        label="Verb sense 1",
                        card_state=SelectiveCardState.NEW,
                    ),
                    SelectiveCardStateEntry(
                        note_key=other_build.candidate.note_key,
                        label="Noun sense 1",
                        card_state=SelectiveCardState.NEW,
                    ),
                ),
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key=source_base,
                        label="Verb family",
                        card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                        note_id=7,
                    ),
                    SelectiveCardStateEntry(
                        note_key=other_base,
                        label="Noun family",
                        card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                        note_id=8,
                    ),
                ),
            )
        )
        state = NoteEditState(
            note_id=7,
            note_key=source_base,
            fields={"NoteKey": source_base},
            revision="revision-7",
        )

        with self.assertRaisesRegex(ValueError, "different unsplit family"):
            workflow._persist_unsplit_migration(
                state,
                preview,
                {"source": source_build, "other": other_build},
                preserve_option_id="source",
                preserve_build=source_build,
                repository=repository,
                positioning_service=positioning_service,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.ensure_note_revision.assert_not_called()
        repository.update_note_fields_after_revision_check.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()


def _equivalent_keys() -> tuple[str, str]:
    canonical_key = build_base_note_key(
        trad="\u540c",
        simp="\u540c",
        pos_key="noun",
        pinyin="tong2",
    )
    legacy_key = NOTE_KEY_SEPARATOR.join(
        ("\u540c", "\u540c", "noun", "tong2")
    )
    return canonical_key, legacy_key


def _candidate(note_key: str) -> GeneratedNoteCandidate:
    return GeneratedNoteCandidate(
        term="\u540c",
        note_key=note_key,
        fields={
            "NoteKey": note_key,
            "Traditional": "\u540c",
            "AltForms": "",
        },
        tags=["anki_builder"],
        media=[],
        display_label="\u540c",
        detail_label="Noun",
    )


def _definition_preview(
    snapshot: SelectiveCardStateSnapshot | None = None,
) -> Mock:
    return Mock(
        term="\u540c",
        definition_lookup=Mock(has_definition=True),
        bundles=(),
        seed_pronunciation="tong2",
        card_state_snapshot=snapshot or SelectiveCardStateSnapshot(),
    )


def _repository_with_index(existing_index: dict[str, ExistingNote]) -> Mock:
    repository = Mock()
    repository.profile = _profile()
    repository.sync_after_write = True
    repository.find_existing_notes.return_value = existing_index
    repository.note_field_value.return_value = ""
    return repository


def _workflow(
    repository: Mock,
) -> tuple[SenseSplitCardWorkflow, Mock, ImmediateMutationSyncCoordinator]:
    sessions = Mock()
    sessions.open.return_value = MagicMock()
    sessions.open.return_value.__enter__.return_value = repository
    sessions.open.return_value.__exit__.return_value = False
    positioning_service = Mock()
    positioning_service.move_to_position.return_value = QueuePositioningBatch()
    positioning_services = Mock()
    positioning_services.create.return_value = positioning_service
    coordinator = ImmediateMutationSyncCoordinator()
    workflow = SenseSplitCardWorkflow(
        profile=_profile(),
        repository_sessions=sessions,
        card_template=ChineseVocabTemplate(),
        positioning_services=positioning_services,
        language_pack=Mock(),
        audio_facade=Mock(),
        image_repository=Mock(),
        media_dir=Path("runtime/test-media"),
        mutation_identity=MutationIdentity("legacy-equivalent-definition"),
        app_user_id=1,
        sync_coordinator=coordinator,
        mutation_journal=Mock(),
    )
    return workflow, positioning_service, coordinator


def _profile() -> StudyProfile:
    return StudyProfile(
        profile_id="profile",
        display_name="Profile",
        anki_runtime_id="primary",
        deck_name="Deck",
        model_name="Model",
    )


if __name__ == "__main__":
    unittest.main()
