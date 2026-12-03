"""Tests for add-card persistence and positioning operations."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from anki_builder_app.deck_content.models import (
    AltFormPatch,
    GeneratedNoteCandidate,
    MediaAsset,
    QueuePositioningBatch,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationIdentity,
    MutationRecoveryRequiredError,
    PostWriteSyncState,
    PreWriteSyncRetryableError,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    managed_field_value_sha256,
)
from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.deck_content.workflows.add_card_preparation import (
    _add_variant_to_candidate,
)
from anki_builder_app.deck_content.workflows.add_card_upsert import (
    _patch_alt_forms_on_notes,
    _persist_alt_form_patch,
    _safe_print,
    add_new_candidates,
    filter_addable_candidates,
    resolve_existing_note_for_keys,
    store_candidate_media,
    upsert_candidate_results,
)
from anki_builder_app.deck_content.workflows.note_lookup import find_canonical_notes
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
from anki_builder_app.libs.anki_connect import ExistingNote
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


class AddCardUpsertTests(unittest.TestCase):
    """Exercise the extracted persistence service without transport dependencies."""

    def test_find_canonical_notes_returns_empty_after_equivalent_terms_miss(
        self,
    ) -> None:
        candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("same", "other"),
        )
        language_pack = Mock()
        language_pack.canonical_lookup_term.side_effect = lambda term: term

        with patch(
            "anki_builder_app.deck_content.workflows.note_lookup."
            "find_notes_by_lookup_term",
            return_value=[],
        ) as find_notes:
            canonical, notes = find_canonical_notes(
                candidate.canonical_candidates,
                repository=Mock(),
                card_template=ChineseVocabTemplate(),
                language_pack=language_pack,
            )

        self.assertIsNone(canonical)
        self.assertEqual(notes, [])
        self.assertEqual(find_notes.call_count, 2)

    def test_patch_alt_forms_updates_revision_and_skips_existing_variant(
        self,
    ) -> None:
        repository = Mock()
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        candidate = AltFormPatch(
            term="a&b",
            canonical_candidates=("canonical",),
        )
        notes = [
            NoteEditState(
                note_id=1,
                note_key="one",
                fields={"AltForms": "old"},
                revision="revision-1",
            ),
            NoteEditState(
                note_id=2,
                note_key="two",
                fields={"AltForms": "a&amp;b"},
                revision="revision-existing",
            ),
        ]

        updated, messages = _patch_alt_forms_on_notes(
            repository,
            candidate,
            "canonical",
            notes,
            ChineseVocabTemplate(),
        )

        self.assertEqual(updated, 1)
        self.assertEqual(
            messages,
            ["patched AltForms on canonical \u2190 a&b"],
        )
        repository.update_note_fields_after_revision_check.assert_called_once_with(
            1,
            {"AltForms": "old  /  a&amp;b"},
            expected_revision="revision-1",
        )
        repository.add_tags_if_revision.assert_called_once_with(
            1,
            ["has-alt-forms"],
            expected_revision="revision-2",
        )
        self.assertEqual(notes[0].revision, "revision-3")
        self.assertEqual(notes[1].revision, "revision-existing")

    def test_patch_alt_forms_skips_templates_without_an_alt_forms_field(self) -> None:
        template = ChineseVocabTemplate()
        object.__setattr__(template, "alt_forms_field", None)

        result = _patch_alt_forms_on_notes(
            Mock(),
            AltFormPatch(term="variant", canonical_candidates=("canonical",)),
            "canonical",
            [],
            template,
        )

        self.assertEqual(result, (0, []))

    def test_variant_update_skips_template_without_an_alt_forms_field(self) -> None:
        template = ChineseVocabTemplate()
        object.__setattr__(template, "alt_forms_field", None)
        candidate = _candidate(alt_forms="")

        _add_variant_to_candidate(candidate, "variant", template)

        self.assertEqual(candidate.fields["AltForms"], "")

    def test_persist_alt_form_patch_updates_existing_note(self) -> None:
        candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={"AltForms": ""},
            revision="revision",
        )
        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "find_canonical_notes",
                return_value=("canonical", [state]),
            ),
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "_patch_alt_forms_on_notes",
                return_value=(1, ["patched"]),
            ) as patch_notes,
        ):
            result = _persist_alt_form_patch(
                Mock(),
                candidate,
                language_pack=Mock(),
                card_template=ChineseVocabTemplate(),
            )

        self.assertEqual((result.updated, result.messages), (1, ("patched",)))
        self.assertEqual(result.written_notes, (state,))
        patch_notes.assert_called_once()

    def test_persist_alt_form_patch_rejects_changed_canonical_state(self) -> None:
        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "find_canonical_notes",
                return_value=(None, []),
            ),
            self.assertRaisesRegex(AnkiConflictError, "changed while"),
        ):
            _persist_alt_form_patch(
                Mock(),
                AltFormPatch(
                    term="variant",
                    canonical_candidates=("canonical",),
                ),
                language_pack=Mock(),
                card_template=ChineseVocabTemplate(),
            )

    def test_store_candidate_media_deduplicates_assets_across_candidates(self) -> None:
        repository = Mock()
        shared = MediaAsset(filename="shared.mp3", path=Path("shared.mp3"))
        unique = MediaAsset(filename="unique.mp3", path=Path("unique.mp3"))
        candidate = _candidate(media=[shared, unique])
        stored_media = {"shared.mp3"}

        store_candidate_media(repository, candidate, stored_media)

        repository.store_media_file.assert_called_once_with(unique)
        self.assertEqual(stored_media, {"shared.mp3", "unique.mp3"})

    def test_safe_print_falls_back_to_ascii_escape(self) -> None:
        encoding_error = UnicodeEncodeError("ascii", "\u6e2c", 0, 1, "unsupported")

        with patch("builtins.print", side_effect=[encoding_error, None]) as printer:
            _safe_print("value:\u6e2c")

        self.assertEqual(
            printer.call_args_list,
            [call("value:\u6e2c"), call("value:\\u6e2c")],
        )

    def test_filter_and_add_candidates_report_each_rejection_path(self) -> None:
        repository = Mock()
        first = _candidate(term="first", note_key="first")
        second = _candidate(term="second", note_key="second")
        repository.build_add_note_payload.side_effect = [
            {"candidate": "first"},
            {"candidate": "second"},
        ]
        repository.can_add_notes.return_value = [False, True]
        messages: list[str] = []

        payloads, candidates, rejected = filter_addable_candidates(
            repository,
            [first, second],
            messages,
        )

        self.assertEqual(payloads, [{"candidate": "second"}])
        self.assertEqual(candidates, [second])
        self.assertEqual(rejected, 1)
        self.assertEqual(messages, ["rejected first (Verb)"])

        repository.add_notes.return_value = [None, 42]
        repository.note_card_ids.return_value = [420]
        repository.note_revision.return_value = "revision-42"
        baseline = {"existing": ExistingNote(note_id=7, card_ids=[70])}
        added, rejected, created = add_new_candidates(
            repository,
            [{"candidate": "first"}, {"candidate": "second"}],
            [first, second],
            messages,
            baseline_note_index=baseline,
        )

        self.assertEqual((added, rejected), (1, 1))
        self.assertEqual(created[0].note_id, 42)
        self.assertEqual(created[0].card_ids, (420,))
        self.assertEqual(created[0].revision, "revision-42")
        self.assertEqual(messages[-2:], ["failed first (Verb)", "added second (Verb)"])
        repository.add_notes.assert_called_once_with(
            [{"candidate": "first"}, {"candidate": "second"}],
            baseline_note_index=baseline,
        )

    def test_upsert_candidate_results_handles_alt_form_patch_as_a_write(
        self,
    ) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.find_existing_notes.return_value = {
            "key": ExistingNote(note_id=1, card_ids=[10])
        }
        repository.can_add_notes.return_value = []
        repository.add_notes.return_value = []
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            fields={"NoteKey": "key", "AltForms": ""},
            revision="revision-1",
        )
        coordinator = ImmediateMutationSyncCoordinator()

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_upsert."
            "find_canonical_notes",
            side_effect=[("canonical", [state]), ("canonical", [state])],
        ) as find_notes:
            summary = upsert_candidate_results(
                ["variant"],
                [candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("alt-form-test"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(summary.updated, 1)
        self.assertEqual(
            summary.messages,
            ["patched AltForms on canonical \u2190 variant"],
        )
        self.assertEqual(find_notes.call_count, 2)
        self.assertEqual(coordinator.completed_postcondition.targets[0].note_id, 1)
        self.assertIsNone(
            coordinator.completed_postcondition.targets[0].expected_deck_name
        )
        self.assertEqual(
            [
                field.field_name
                for field in coordinator.completed_postcondition.targets[
                    0
                ].managed_fields
            ],
            ["AltForms"],
        )
        self.assertEqual(repository.sync_full.call_count, 2)
        self.assertEqual(repository.method_calls[0], call.sync_full())

    def test_generated_update_and_alt_patch_receipt_uses_final_alt_forms(self) -> None:
        repository = _repository_with_index(
            {"note-key": ExistingNote(note_id=7, card_ids=[70])}
        )
        repository.note_field_value.return_value = "old"
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        positioning_service = Mock()
        positioning_service.move_to_position.return_value = QueuePositioningBatch()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        state = NoteEditState(
            note_id=7,
            note_key="note-key",
            fields={"NoteKey": "note-key", "AltForms": "old"},
            revision="revision-1",
        )
        generated = _candidate(alt_forms="generated")
        patch_candidate = AltFormPatch("variant", ("canonical",))

        def update_fields(_note_id: int, fields: dict[str, str]) -> None:
            state.fields.update(fields)

        repository.update_note_fields.side_effect = update_fields
        coordinator = ImmediateMutationSyncCoordinator()
        with patch(
            "anki_builder_app.deck_content.workflows.add_card_upsert."
            "find_canonical_notes",
            side_effect=[("canonical", [state]), ("canonical", [state])],
        ):
            upsert_candidate_results(
                ["term", "variant"],
                [generated, patch_candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("same-note-final-fields"),
                sync_coordinator=coordinator,
            )

        condition = coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual(len(condition.targets), 1)
        target = condition.targets[0]
        self.assertEqual(target.expected_deck_name, "Deck")
        digests = {
            field.field_name: field.value_sha256 for field in target.managed_fields
        }
        self.assertEqual(
            digests["AltForms"],
            managed_field_value_sha256("old  /  generated  /  variant"),
        )

    def test_duplicate_generated_note_keys_fail_before_preflight_or_write(self) -> None:
        repository = _repository_with_index({})
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaisesRegex(
            AnkiConflictError,
            "generated candidates contains duplicate note identity",
        ):
            upsert_candidate_results(
                ["term"],
                [_candidate(), _candidate(term="duplicate payload")],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("duplicate-candidates"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.sync_full.assert_not_called()
        repository.find_existing_notes.assert_not_called()
        repository.update_note_fields.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()

    def test_candidate_and_rendered_note_key_mismatch_fails_before_write(self) -> None:
        repository = _repository_with_index({})
        candidate = _candidate(note_key="lookup-key")
        candidate.fields["NoteKey"] = "persisted-key"
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaisesRegex(
            AnkiConflictError,
            "note identity does not match its rendered NoteKey field",
        ):
            upsert_candidate_results(
                ["term"],
                [candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("candidate-key-mismatch"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.sync_full.assert_not_called()
        repository.find_existing_notes.assert_not_called()
        repository.update_note_fields.assert_not_called()
        repository.add_notes.assert_not_called()

    def test_previewed_new_target_cannot_drift_into_an_update(self) -> None:
        repository = _repository_with_index(
            {"note-key": ExistingNote(note_id=7, card_ids=[70])}
        )
        repository.card_suspension_states.return_value = {70: False}
        coordinator = ImmediateMutationSyncCoordinator()
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key="note-key",
                    label="Term family",
                    card_state=SelectiveCardState.NEW,
                ),
            )
        )

        with self.assertRaisesRegex(AnkiConflictError, "changed after preview"):
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("new-to-update-drift"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=snapshot,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.sync_full.assert_called_once_with()
        repository.update_note_fields.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()

    def test_cardless_update_requires_explicit_recreate_before_arming(self) -> None:
        repository = _repository_with_index(
            {"note-key": ExistingNote(note_id=7, card_ids=[])}
        )
        coordinator = ImmediateMutationSyncCoordinator()
        snapshot = _cardless_snapshot(note_id=7)

        with self.assertRaisesRegex(AnkiConflictError, "use Recreate Card"):
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("cardless-update"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=snapshot,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.ensure_note_cards.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()
        repository.delete_notes.assert_not_called()

    def test_explicit_recreate_generates_cards_on_the_same_note(self) -> None:
        repository = _repository_with_index(
            {"note-key": ExistingNote(note_id=7, card_ids=[])}
        )
        repository.ensure_note_cards.return_value = [701]
        positioning_service = Mock()
        positioning_service.move_to_position.return_value = QueuePositioningBatch()
        positioning_service.position_by_frequency.return_value = (
            QueuePositioningBatch()
        )
        coordinator = ImmediateMutationSyncCoordinator()

        summary = upsert_candidate_results(
            ["term"],
            [_candidate()],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("cardless-recreate"),
            sync_coordinator=coordinator,
            expected_card_state_snapshot=_cardless_snapshot(note_id=7),
            recreate_missing_cards=True,
        )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        self.assertTrue(any("recreated card" in item for item in summary.messages))
        repository.update_note_fields.assert_called_once_with(7, _candidate().fields)
        repository.ensure_note_cards.assert_called_once_with(7, "note-key")
        repository.add_notes.assert_not_called()
        repository.delete_notes.assert_not_called()
        positioning_service.move_to_position.assert_called_once()
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertIsNotNone(coordinator.completed_postcondition)
        self.assertEqual(
            [
                target.note_id
                for target in coordinator.completed_postcondition.targets
            ],
            [7],
        )

    def test_recreate_uses_the_candidate_key_after_updating_a_legacy_alias(
        self,
    ) -> None:
        canonical_key = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        legacy_key = NOTE_KEY_SEPARATOR.join(
            ("\u540c", "\u540c", "noun", "tong2")
        )
        self.assertNotEqual(canonical_key, legacy_key)
        repository = _repository_with_index(
            {legacy_key: ExistingNote(note_id=7, card_ids=[])}
        )
        repository.ensure_note_cards.return_value = [701]
        positioning_service = Mock()
        positioning_service.move_to_position.return_value = QueuePositioningBatch()
        positioning_service.position_by_frequency.return_value = (
            QueuePositioningBatch()
        )
        candidate = _candidate(term="\u540c", note_key=canonical_key)

        upsert_candidate_results(
            ["\u540c"],
            [candidate],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("legacy-alias-recreate"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
            expected_card_state_snapshot=_cardless_snapshot_for(
                note_id=7,
                note_key=legacy_key,
            ),
            recreate_missing_cards=True,
        )

        repository.update_note_fields.assert_called_once_with(7, candidate.fields)
        repository.ensure_note_cards.assert_called_once_with(7, canonical_key)

    def test_generated_update_then_alt_form_keeps_canonical_receipt_key(
        self,
    ) -> None:
        self._assert_legacy_alias_receipt_uses_final_key(generated_first=True)

    def test_alt_form_then_generated_update_keeps_canonical_receipt_key(
        self,
    ) -> None:
        self._assert_legacy_alias_receipt_uses_final_key(generated_first=False)

    def _assert_legacy_alias_receipt_uses_final_key(
        self,
        *,
        generated_first: bool,
    ) -> None:
        canonical_key = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        legacy_key = NOTE_KEY_SEPARATOR.join(
            ("\u540c", "\u540c", "noun", "tong2")
        )
        repository = _repository_with_index(
            {legacy_key: ExistingNote(note_id=7, card_ids=[70])}
        )
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        positioning_service = Mock()
        positioning_service.move_to_position.return_value = QueuePositioningBatch()
        positioning_service.position_by_frequency.return_value = (
            QueuePositioningBatch()
        )
        coordinator = ImmediateMutationSyncCoordinator()
        generated = _candidate(term="\u540c", note_key=canonical_key)
        alt_form = AltFormPatch("variant", ("\u540c",))
        planned_state = NoteEditState(
            note_id=7,
            note_key=legacy_key,
            fields={"NoteKey": legacy_key, "AltForms": "old"},
            revision="revision-1",
        )
        persisted_state = NoteEditState(
            note_id=7,
            note_key=canonical_key if generated_first else legacy_key,
            fields={
                "NoteKey": canonical_key if generated_first else legacy_key,
                "AltForms": "old",
            },
            revision="revision-after-generated" if generated_first else "revision-1",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_upsert."
            "find_canonical_notes",
            side_effect=[
                ("\u540c", [planned_state]),
                ("\u540c", [persisted_state]),
            ],
        ):
            upsert_candidate_results(
                ["\u540c", "variant"],
                [generated, alt_form]
                if generated_first
                else [alt_form, generated],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity(
                    "legacy-alias-generated-first"
                    if generated_first
                    else "legacy-alias-alt-form-first"
                ),
                sync_coordinator=coordinator,
            )

        condition = coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual(len(condition.targets), 1)
        self.assertEqual(
            condition.targets[0].note_key_sha256,
            managed_field_value_sha256(canonical_key),
        )
        self.assertEqual(
            [field.field_name for field in condition.targets[0].managed_fields],
            ["AltForms", "NoteKey", "Traditional"],
        )

    def test_cardless_alt_form_patch_requires_recreate_before_arming(self) -> None:
        repository = _repository_with_index(
            {"canonical-key": ExistingNote(note_id=7, card_ids=[])}
        )
        coordinator = ImmediateMutationSyncCoordinator()
        candidate = AltFormPatch("variant", ("canonical",))
        state = NoteEditState(
            note_id=7,
            note_key="canonical-key",
            fields={"NoteKey": "canonical-key", "AltForms": "old"},
            revision="revision-1",
        )

        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "find_canonical_notes",
                return_value=("canonical", [state]),
            ),
            self.assertRaisesRegex(AnkiConflictError, "use Recreate Card"),
        ):
            upsert_candidate_results(
                ["variant"],
                [candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("cardless-alt-form"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=_cardless_snapshot_for(
                    note_id=7,
                    note_key="canonical-key",
                ),
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields_after_revision_check.assert_not_called()
        repository.ensure_note_cards.assert_not_called()

    def test_cardless_alt_form_patch_recreates_exact_pinned_note(self) -> None:
        repository = _repository_with_index(
            {"canonical-key": ExistingNote(note_id=7, card_ids=[])}
        )
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        repository.ensure_note_cards.return_value = [701]
        coordinator = ImmediateMutationSyncCoordinator()
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        candidate = AltFormPatch("variant", ("canonical",))
        state = NoteEditState(
            note_id=7,
            note_key="canonical-key",
            fields={"NoteKey": "canonical-key", "AltForms": "old"},
            revision="revision-1",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_upsert."
            "find_canonical_notes",
            side_effect=[("canonical", [state]), ("canonical", [state])],
        ):
            summary = upsert_candidate_results(
                ["variant"],
                [candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("recreate-alt-form"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=_cardless_snapshot_for(
                    note_id=7,
                    note_key="canonical-key",
                ),
                recreate_missing_cards=True,
            )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        repository.ensure_note_cards.assert_called_once_with(7, "canonical-key")
        repository.add_notes.assert_not_called()
        self.assertEqual(coordinator.arm_calls, 1)
        condition = coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual([target.note_id for target in condition.targets], [7])
        self.assertEqual(
            [field.field_name for field in condition.targets[0].managed_fields],
            ["AltForms"],
        )

    def test_mixed_alt_form_recreate_and_generated_add_have_exact_receipts(
        self,
    ) -> None:
        repository = _repository_with_index(
            {"canonical-key": ExistingNote(note_id=7, card_ids=[])}
        )
        repository.update_note_fields_after_revision_check.return_value = "revision-2"
        repository.add_tags_if_revision.return_value = "revision-3"
        repository.ensure_note_cards.return_value = [701]
        repository.build_add_note_payload.return_value = {"fields": {}, "tags": []}
        repository.can_add_notes.return_value = [True]
        repository.add_notes.return_value = [101]
        repository.note_card_ids.return_value = [201]
        repository.note_revision.return_value = "revision-new"
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        coordinator = ImmediateMutationSyncCoordinator()
        patch_candidate = AltFormPatch("variant", ("canonical",))
        generated_candidate = _candidate(term="new", note_key="new-key")
        state = NoteEditState(
            note_id=7,
            note_key="canonical-key",
            fields={"NoteKey": "canonical-key", "AltForms": "old"},
            revision="revision-1",
        )
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key="canonical-key",
                    label="Canonical family",
                    card_state=SelectiveCardState.EXISTING_NO_CARDS,
                    note_id=7,
                ),
                SelectiveCardStateEntry(
                    note_key="new-key",
                    label="New family",
                    card_state=SelectiveCardState.NEW,
                ),
            )
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_upsert."
            "find_canonical_notes",
            side_effect=[("canonical", [state]), ("canonical", [state])],
        ):
            summary = upsert_candidate_results(
                ["variant", "new"],
                [patch_candidate, generated_candidate],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("mixed-alt-form-recreate"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=snapshot,
                recreate_missing_cards=True,
            )

        self.assertEqual((summary.added, summary.updated), (1, 1))
        repository.ensure_note_cards.assert_called_once_with(7, "canonical-key")
        repository.add_notes.assert_called_once()
        condition = coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual([target.note_id for target in condition.targets], [7, 101])
        fields_by_note_id = {
            target.note_id: [field.field_name for field in target.managed_fields]
            for target in condition.targets
        }
        self.assertEqual(fields_by_note_id[7], ["AltForms"])
        self.assertEqual(
            fields_by_note_id[101],
            ["AltForms", "NoteKey", "Traditional"],
        )

    def test_deleted_cardless_target_is_refreshable_before_arming(self) -> None:
        repository = _repository_with_index({})
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaises(SelectiveCardStateDriftError) as raised:
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("cardless-deleted"),
                sync_coordinator=coordinator,
                expected_card_state_snapshot=_cardless_snapshot(note_id=7),
                recreate_missing_cards=True,
            )

        self.assertTrue(raised.exception.existing_note_was_deleted)
        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.ensure_note_cards.assert_not_called()
        repository.add_notes.assert_not_called()

    def test_missing_alt_form_canonical_is_safe_before_the_first_write(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {}
        coordinator = ImmediateMutationSyncCoordinator()

        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "find_canonical_notes",
                return_value=(None, []),
            ),
            self.assertRaises(AnkiConflictError),
        ):
            upsert_candidate_results(
                ["variant"],
                [AltFormPatch("variant", ("canonical",))],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("missing-canonical"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        self.assertEqual(coordinator.block_calls, 0)
        self.assertEqual(coordinator.complete_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.sync_full.assert_called_once_with()

    def test_existing_note_read_failure_is_safe_before_the_first_write(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {
            "note-key": ExistingNote(note_id=7, card_ids=[70])
        }
        repository.note_field_value.side_effect = ConnectionResetError(
            "read failed"
        )
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaisesRegex(ConnectionResetError, "read failed"):
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("existing-read-failure"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        self.assertEqual(coordinator.block_calls, 0)
        self.assertEqual(coordinator.complete_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.sync_full.assert_called_once_with()

    def test_legacy_equivalent_unsplit_key_updates_the_existing_note(self) -> None:
        canonical_key = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        legacy_key = NOTE_KEY_SEPARATOR.join(
            ("\u540c", "\u540c", "noun", "tong2")
        )
        repository = _repository_with_index(
            {legacy_key: ExistingNote(note_id=7, card_ids=[70])}
        )
        positioning_service = Mock()
        positioning_service.move_to_position.return_value = QueuePositioningBatch()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        candidate = _candidate(term="\u540c", note_key=canonical_key)

        summary = upsert_candidate_results(
            ["\u540c"],
            [candidate],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("legacy-equivalent-update"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        repository.update_note_fields.assert_called_once_with(7, candidate.fields)
        repository.build_add_note_payload.assert_not_called()
        positioning_service.move_to_position.assert_called_once()

    def test_ambiguous_equivalent_unsplit_keys_fail_before_mutation(self) -> None:
        canonical_key = build_base_note_key(
            trad="\u540c",
            simp="\u540c",
            pos_key="noun",
            pinyin="tong2",
        )
        legacy_key = NOTE_KEY_SEPARATOR.join(
            ("\u540c", "\u540c", "noun", "tong2")
        )
        repository = _repository_with_index(
            {
                canonical_key: ExistingNote(note_id=7, card_ids=[70]),
                legacy_key: ExistingNote(note_id=8, card_ids=[80]),
            }
        )
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaisesRegex(
            AnkiConflictError,
            "multiple existing Anki notes match equivalent note keys",
        ):
            upsert_candidate_results(
                ["\u540c"],
                [_candidate(term="\u540c", note_key=canonical_key)],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("ambiguous-equivalent-update"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 0)
        repository.update_note_fields.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.add_notes.assert_not_called()
        repository.sync_full.assert_called_once_with()

    def test_equivalent_aliases_for_the_same_note_are_not_ambiguous(self) -> None:
        existing = ExistingNote(note_id=7, card_ids=[70])

        resolved = resolve_existing_note_for_keys(
            {"canonical": existing, "legacy": existing},
            ("canonical", "legacy"),
            requested_note_key="canonical",
        )

        self.assertIs(resolved, existing)

    def test_preflight_failure_prevents_every_add_mutation(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.sync_full.side_effect = ConnectionResetError("offline")

        with self.assertRaises(PreWriteSyncRetryableError):
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=Mock(),
                language_pack=Mock(),
                mutation_identity=MutationIdentity("preflight-blocked-add"),
                sync_coordinator=ImmediateMutationSyncCoordinator(),
            )

        repository.sync_full.assert_called_once_with()
        repository.ensure_ready.assert_not_called()
        repository.find_existing_notes.assert_not_called()
        repository.store_media_file.assert_not_called()
        repository.update_note_fields.assert_not_called()
        repository.add_notes.assert_not_called()

    def test_preflight_downloads_remote_deletion_before_readding_note(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {
            "note-key": ExistingNote(note_id=7, card_ids=[70])
        }
        sync_count = 0

        def sync_full() -> None:
            nonlocal sync_count
            sync_count += 1
            if sync_count == 1:
                repository.find_existing_notes.return_value = {}

        repository.sync_full.side_effect = sync_full
        repository.build_add_note_payload.return_value = {
            "deckName": "Deck",
            "modelName": "Model",
            "fields": {"NoteKey": "note-key"},
            "tags": [],
        }
        repository.can_add_notes.return_value = [True]
        repository.add_notes.return_value = [101]
        repository.note_card_ids.return_value = [201]
        repository.note_revision.return_value = "revision-1"
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()

        summary = upsert_candidate_results(
            ["term"],
            [_candidate()],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("delete-sync-readd"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        self.assertEqual(summary.added, 1)
        self.assertEqual(sync_count, 2)
        repository.add_notes.assert_called_once()
        first_sync = repository.method_calls.index(call.sync_full())
        lookup = repository.method_calls.index(
            call.find_existing_notes(
                note_keys=("note-key",),
                note_key_prefixes=(f"note-key{NOTE_KEY_SEPARATOR}s",),
                deck_name="Deck",
            )
        )
        self.assertLess(first_sync, lookup)

    def test_sync_failure_preserves_added_summary_and_exact_undo_receipt(self) -> None:
        profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository = Mock()
        repository.profile = profile
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {}
        repository.build_add_note_payload.return_value = {"fields": {}, "tags": []}
        repository.can_add_notes.return_value = [True]
        repository.add_notes.return_value = [101]
        repository.note_card_ids.return_value = [201]
        repository.note_revision.return_value = "revision-1"
        repository.sync_full.side_effect = [
            None,
            ConnectionResetError("lost sync response"),
        ]
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()

        summary = upsert_candidate_results(
            ["term"],
            [_candidate()],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("add-committed"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        self.assertEqual(summary.added, 1)
        self.assertEqual(summary.mutation.sync.state, PostWriteSyncState.PENDING)
        self.assertIsNotNone(summary.undo_receipt)
        self.assertEqual(summary.undo_receipt.created_notes[0].note_id, 101)
        repository.add_notes.assert_called_once()
        self.assertEqual(repository.sync_full.call_count, 2)

    def test_positioning_failure_after_add_blocks_without_upload_or_retry(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {}
        repository.build_add_note_payload.return_value = {"fields": {}, "tags": []}
        repository.can_add_notes.return_value = [True]
        repository.add_notes.return_value = [101]
        repository.note_card_ids.return_value = [201]
        repository.note_revision.return_value = "revision-1"
        positioning_service = Mock()
        positioning_service.position_by_frequency.side_effect = RuntimeError(
            "private positioning detail"
        )
        coordinator = ImmediateMutationSyncCoordinator()

        with self.assertRaises(MutationRecoveryRequiredError) as raised:
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("partial-add"),
                sync_coordinator=coordinator,
            )

        repository.add_notes.assert_called_once()
        repository.sync_full.assert_called_once_with()
        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )
        self.assertIn("Do not retry", str(raised.exception))
        self.assertNotIn("private positioning detail", str(raised.exception))

    def test_receipt_construction_failure_after_write_blocks_the_mutation(self) -> None:
        repository = _repository_with_index({})
        repository.build_add_note_payload.return_value = {"fields": {}, "tags": []}
        repository.can_add_notes.return_value = [True]
        repository.add_notes.return_value = [101]
        repository.note_card_ids.return_value = [201]
        repository.note_revision.return_value = "revision-1"
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()
        coordinator = ImmediateMutationSyncCoordinator()

        with (
            patch(
                "anki_builder_app.deck_content.workflows.add_card_upsert."
                "build_note_cards_postcondition",
                side_effect=ValueError("malformed receipt"),
            ),
            self.assertRaises(MutationRecoveryRequiredError),
        ):
            upsert_candidate_results(
                ["term"],
                [_candidate()],
                repository=repository,
                card_template=ChineseVocabTemplate(),
                positioning_service=positioning_service,
                language_pack=Mock(),
                mutation_identity=MutationIdentity("receipt-build-failure"),
                sync_coordinator=coordinator,
            )

        self.assertEqual(coordinator.arm_calls, 1)
        self.assertEqual(coordinator.block_calls, 1)
        self.assertEqual(coordinator.complete_calls, 0)
        repository.sync_full.assert_called_once_with()

    def test_empty_persistence_result_does_not_enqueue_post_write_sync(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {}
        repository.can_add_notes.return_value = []
        repository.add_notes.return_value = []
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()

        summary = upsert_candidate_results(
            ["missing"],
            [],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("empty-add"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        self.assertEqual(summary.mutation.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(summary.mutation.sync.state, PostWriteSyncState.NOT_REQUESTED)
        repository.sync_full.assert_called_once_with()

    def test_all_rejected_without_media_is_a_zero_write_result(self) -> None:
        repository = Mock()
        repository.profile = StudyProfile(
            profile_id="profile",
            display_name="Profile",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        repository.sync_after_write = True
        repository.find_existing_notes.return_value = {}
        repository.build_add_note_payload.return_value = {"fields": {}, "tags": []}
        repository.can_add_notes.return_value = [False]
        repository.add_notes.return_value = []
        positioning_service = Mock()
        positioning_service.position_by_frequency.return_value = QueuePositioningBatch()

        summary = upsert_candidate_results(
            ["term"],
            [_candidate()],
            repository=repository,
            card_template=ChineseVocabTemplate(),
            positioning_service=positioning_service,
            language_pack=Mock(),
            mutation_identity=MutationIdentity("rejected-add"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        )

        self.assertEqual(summary.rejected, 1)
        self.assertEqual(summary.mutation.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(summary.mutation.sync.state, PostWriteSyncState.NOT_REQUESTED)
        repository.store_media_file.assert_not_called()
        repository.sync_full.assert_called_once_with()


def _candidate(
    *,
    term: str = "term",
    note_key: str = "note-key",
    alt_forms: str = "",
    media: list[MediaAsset] | None = None,
) -> GeneratedNoteCandidate:
    return GeneratedNoteCandidate(
        term=term,
        note_key=note_key,
        fields={
            "NoteKey": note_key,
            "Traditional": term,
            "AltForms": alt_forms,
        },
        tags=["anki_builder"],
        media=list(media or []),
        display_label=term,
        detail_label="Verb",
    )


def _repository_with_index(
    existing_index: dict[str, ExistingNote],
) -> Mock:
    repository = Mock()
    repository.profile = StudyProfile(
        profile_id="profile",
        display_name="Profile",
        anki_runtime_id="primary",
        deck_name="Deck",
        model_name="Model",
    )
    repository.sync_after_write = True
    repository.find_existing_notes.return_value = existing_index
    repository.note_field_value.return_value = ""
    repository.can_add_notes.return_value = []
    repository.add_notes.return_value = []
    return repository


def _cardless_snapshot(*, note_id: int) -> SelectiveCardStateSnapshot:
    return _cardless_snapshot_for(note_id=note_id, note_key="note-key")


def _cardless_snapshot_for(
    *,
    note_id: int,
    note_key: str,
) -> SelectiveCardStateSnapshot:
    return SelectiveCardStateSnapshot(
        unsplit_cards=(
            SelectiveCardStateEntry(
                note_key=note_key,
                label="Term family",
                card_state=SelectiveCardState.EXISTING_NO_CARDS,
                note_id=note_id,
            ),
        )
    )


if __name__ == "__main__":
    unittest.main()
