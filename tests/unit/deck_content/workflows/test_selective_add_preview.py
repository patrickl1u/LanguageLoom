"""Tests for interface-neutral selective sense card workflows."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
import unittest
from tests.helpers.selective_workflows import (SelectiveLanguagePack, _workflow as selective_workflows)
from anki_builder_app.deck_content.workflows.selective_add_models import SplitEligibilityCode
from unittest.mock import patch

from anki_builder_app.anki_runtime.errors import AnkiConflictError
from anki_builder_app.content.definition_lookup import (
    DefinitionEvidenceSentence,
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
    equivalent_sense_note_keys,
)
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
    custom_definition_bundle_indices,
    custom_definition_bundle_block_reason,
    definition_lookup_example,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    LanguagePack,
    PronunciationOption,
)
from anki_builder_app.libs.anki_connect import ExistingNote
from tests.helpers.language_packs import chinese_language_pack_with_entries, zhou_rows


TERM = "\u8a8d\u540c"
SECONDARY = "\u8ba4\u540c"
DEFAULT_READING = "ren4 tong2"
ALTERNATE_READING = "r\u00e8nt\u00f3ng"


class SelectiveAddWorkflowTests(unittest.TestCase):
    def test_dictionary_and_custom_drafts_do_not_open_anki_or_assume_new_targets(self) -> None:
        repository = _FakeRepository()
        sessions = _FakeRepositorySessions(repository)
        workflow = _workflow(repository, sessions=sessions)
        preview = workflow.build_preview(TERM)
        self.assertEqual(sessions.open_count, 0)
        self.assertIs(preview.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        self.assertTrue(all(option.card_state is SelectiveCardState.UNKNOWN for option in preview.options))
        custom = workflow.apply_custom_definition(
            preview, DefinitionOverride(definition="custom sense", part_of_speech="Verb"),
            bundle_index=0, bundle_pronunciations={},
        )
        self.assertEqual(sessions.open_count, 0)
        prepared = workflow.prepare_card_state_capture(custom)
        self.assertEqual(sessions.open_count, 0)
        with sessions.open() as lane:
            captured = workflow.capture_card_states(lane, prepared)
        self.assertEqual(sessions.open_count, 1)
        self.assertIs(captured.card_state_snapshot.status, SelectiveCardStatus.READY)

    def test_kaikki_zhou_preview_preserves_etymologies_and_bundle_reading(self) -> None:
        rows = zhou_rows()
        workflow = _workflow(_FakeRepository(), language_pack=chinese_language_pack_with_entries(rows))

        preview = workflow.prepare_add_preview("粥")

        self.assertIsInstance(preview, SelectiveAddPreview)
        assert isinstance(preview, SelectiveAddPreview)
        self.assertEqual([bundle.etymology_number for bundle in preview.bundles], [1, 2])
        self.assertEqual([len(bundle.definitions) for bundle in preview.bundles], [3, 2])
        self.assertEqual([option.pronunciation for option in preview.options], ["zhōu"] * 3 + ["yù"] * 2)
        self.assertEqual(len({option.note_key for option in preview.options}), 5)
        self.assertEqual(preview.options[0].note_key, "粥␟␟character␟zhōu␟k1␟s1")
        self.assertEqual(preview.options[3].note_key, "粥␟␟character␟yù␟k2␟s1")

        changed = workflow.refresh_card_states(
            preview, bundle_pronunciations={1: "zhōu"},
            sense_pronunciations={option.option_id: "zhōu" for option in preview.options},
        )
        self.assertEqual(len({option.note_key for option in changed.options}), 5)
        self.assertEqual(len(changed.card_state_snapshot.unsplit_cards), 2)
        self.assertEqual(changed.options[3].note_key, "粥␟␟character␟zhōu␟k2␟s1")

    def test_reordering_source_entries_keeps_the_same_definition_identities(self) -> None:
        rows = zhou_rows()
        original = _workflow(_FakeRepository(), language_pack=chinese_language_pack_with_entries(rows)).build_preview("粥")
        reordered = _workflow(_FakeRepository(), language_pack=chinese_language_pack_with_entries(list(reversed(rows)))).build_preview("粥")
        self.assertEqual(
            {(option.definition, option.note_key) for option in original.options},
            {(option.definition, option.note_key) for option in reordered.options},
        )

    def test_definition_lookup_example_prefers_reviewed_evidence(self) -> None:
        first = _evidence(1, "first")
        reviewed = _evidence(2, "reviewed")
        result = DefinitionLookupResult(
            status="ok",
            evidence=(first, reviewed),
            evidence_sentence_indices=(1,),
            useful_example_indices=(2,),
        )

        self.assertIs(definition_lookup_example(result), reviewed)
        self.assertIs(
            definition_lookup_example(
                DefinitionLookupResult(status="ok", evidence=(first,))
            ),
            first,
        )
        self.assertIsNone(
            definition_lookup_example(DefinitionLookupResult(status="empty"))
        )

    def test_build_preview_classifies_all_five_card_states(self) -> None:
        base_key = _base_key(DEFAULT_READING)
        sense_key = build_sense_note_key(base_key, 1)
        cases = (
            ("new", None, {}, SelectiveCardState.NEW),
            (
                "unsuspended",
                ExistingNote(note_id=1, card_ids=[11]),
                {11: False},
                SelectiveCardState.EXISTING_UNSUSPENDED,
            ),
            (
                "suspended",
                ExistingNote(note_id=1, card_ids=[11]),
                {11: True},
                SelectiveCardState.EXISTING_SUSPENDED,
            ),
            (
                "mixed",
                ExistingNote(note_id=1, card_ids=[11, 12]),
                {11: False, 12: True},
                SelectiveCardState.EXISTING_MIXED,
            ),
            (
                "no-cards",
                ExistingNote(note_id=1, card_ids=[]),
                {},
                SelectiveCardState.EXISTING_NO_CARDS,
            ),
        )

        for name, existing, suspension_states, expected in cases:
            with self.subTest(name=name):
                repository = _FakeRepository(
                    index=({sense_key: existing} if existing is not None else {}),
                    suspension_states=suspension_states,
                )

                preview = _ready_preview(_workflow(repository), TERM)

                self.assertIs(preview.options[0].card_state, expected)
                target = next(
                    entry
                    for entry in preview.card_state_snapshot.split_cards
                    if entry.option_id == "b0:s1"
                )
                self.assertIs(target.card_state, expected)
                self.assertEqual(target.note_key, sense_key)

    def test_orphan_strict_sibling_is_captured_in_one_suspension_batch(self) -> None:
        base_key = _base_key(DEFAULT_READING)
        orphan_key = build_sense_note_key(base_key, 3)
        repository = _FakeRepository(
            index={orphan_key: ExistingNote(note_id=3, card_ids=[31, 32])},
            suspension_states={31: True, 32: True},
        )

        preview = _ready_preview(_workflow(repository), TERM)

        self.assertEqual(
            [option.card_state for option in preview.options],
            [SelectiveCardState.NEW, SelectiveCardState.NEW],
        )
        orphan = next(
            entry
            for entry in preview.card_state_snapshot.split_cards
            if entry.note_key == orphan_key
        )
        self.assertIs(orphan.card_state, SelectiveCardState.EXISTING_SUSPENDED)
        self.assertFalse(orphan.is_target)
        self.assertTrue(orphan.blocks_direct_write)
        self.assertTrue(preview.has_existing_split_cards)
        self.assertTrue(preview.has_blocking_split_cards)
        self.assertEqual(repository.suspension_calls, [(31, 32)])

    def test_alternate_preview_captures_canonical_split_and_unsplit_notes(
        self,
    ) -> None:
        canonical_base = build_base_note_key(
            trad="canonical",
            simp="",
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        canonical_split = build_sense_note_key(canonical_base, 2)
        repository = _FakeRepository(
            index={
                canonical_base: ExistingNote(note_id=10, card_ids=[110]),
                canonical_split: ExistingNote(note_id=20, card_ids=[220]),
            },
            suspension_states={110: False, 220: True},
            note_info={
                10: _note_info(10, canonical_base, "canonical", "Verb"),
                20: _note_info(20, canonical_split, "canonical", "Verb"),
            },
        )

        with (
            patch(
                "anki_builder_app.deck_content.workflows.selective_add_preview."
                "split_dictionary_bundles_and_patches",
                return_value=(
                    [],
                    [AltFormPatch("variant", ("canonical",))],
                ),
            ),
            patch(
                "anki_builder_app.deck_content.workflows.selective_add_preview."
                "patches_when_no_real_bundles",
                side_effect=lambda _term, _primary, _forms, patches: patches,
            ),
        ):
            preview = _ready_preview(_workflow(repository), "variant")

        self.assertTrue(preview.disabled_reason)
        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [(canonical_base, SelectiveCardState.EXISTING_UNSUSPENDED)],
        )
        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in preview.card_state_snapshot.split_cards
            ],
            [(canonical_split, SelectiveCardState.EXISTING_SUSPENDED)],
        )
        self.assertEqual(repository.suspension_calls, [(110, 220)])

    def test_patch_only_alternate_discloses_new_missing_canonical_target(
        self,
    ) -> None:
        repository = _FakeRepository()
        workflow = _workflow(
            repository,
            language_pack=_MissingCanonicalLanguagePack(),
        )

        def split_targets(term, _primary, bundles):
            if term == "variant":
                return (
                    [],
                    [
                        AltFormPatch(
                            term="variant",
                            canonical_candidates=("first", "supported"),
                        )
                    ],
                )
            return bundles, []

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_preview."
            "split_dictionary_bundles_and_patches",
            side_effect=split_targets,
        ):
            preview = _ready_preview(workflow, "variant")

        expected_key = build_base_note_key(
            trad="supported",
            simp="",
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        self.assertEqual(
            [
                (entry.note_key, entry.card_state, entry.is_target)
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [(expected_key, SelectiveCardState.NEW, True)],
        )
        self.assertEqual(preview.card_state_snapshot.split_cards, ())
        self.assertEqual(repository.suspension_calls, [])

    def test_missing_canonical_target_uses_existing_legacy_key_alias(self) -> None:
        expected_key = build_base_note_key(
            trad="supported",
            simp="",
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        aliases = equivalent_sense_note_keys(expected_key)
        self.assertGreaterEqual(len(aliases), 2)
        legacy_key = aliases[1]
        repository = _FakeRepository(
            index={legacy_key: ExistingNote(note_id=7, card_ids=[77])},
            suspension_states={77: True},
        )
        workflow = _workflow(
            repository,
            language_pack=_MissingCanonicalLanguagePack(),
        )

        def split_targets(term, _primary, bundles):
            if term == "variant":
                return (
                    [],
                    [
                        AltFormPatch(
                            term="variant",
                            canonical_candidates=("first", "supported"),
                        )
                    ],
                )
            return bundles, []

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_preview."
            "split_dictionary_bundles_and_patches",
            side_effect=split_targets,
        ):
            preview = _ready_preview(workflow, "variant")

        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [(legacy_key, SelectiveCardState.EXISTING_SUSPENDED)],
        )
        self.assertEqual(repository.suspension_calls, [(77,)])

    def test_missing_canonical_dedupes_legacy_sibling_aliases(self) -> None:
        target_key = build_base_note_key(
            trad="supported",
            simp="",
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        sibling_aliases = equivalent_sense_note_keys(
            build_sense_note_key(target_key, 3)
        )
        self.assertGreaterEqual(len(sibling_aliases), 2)
        repository = _FakeRepository(
            index={
                sibling_aliases[0]: ExistingNote(note_id=8, card_ids=[88]),
                sibling_aliases[1]: ExistingNote(note_id=8, card_ids=[88]),
            },
            suspension_states={88: False},
        )

        def split_targets(term, _primary, bundles):
            if term == "variant":
                return (
                    [],
                    [AltFormPatch("variant", ("supported",))],
                )
            return bundles, []

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_preview."
            "split_dictionary_bundles_and_patches",
            side_effect=split_targets,
        ):
            preview = _workflow(
                repository,
                language_pack=_MissingCanonicalLanguagePack(),
            ).build_preview("variant")
            preview = _workflow(repository, language_pack=_MissingCanonicalLanguagePack()).refresh_card_states(preview)

        self.assertEqual(len(preview.card_state_snapshot.split_cards), 1)
        sibling = preview.card_state_snapshot.split_cards[0]
        self.assertFalse(sibling.is_target)
        self.assertIs(
            sibling.card_state,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )
        self.assertEqual(repository.suspension_calls, [(88,)])

    def test_mixed_alternate_discloses_new_canonical_and_real_targets(
        self,
    ) -> None:
        repository = _FakeRepository()
        workflow = _workflow(
            repository,
            language_pack=_MissingCanonicalLanguagePack(),
        )

        def split_targets(term, _primary, bundles):
            if term == "variant":
                return (
                    bundles,
                    [
                        AltFormPatch(
                            term="variant",
                            canonical_candidates=("first", "supported"),
                        )
                    ],
                )
            return bundles, []

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_preview."
            "split_dictionary_bundles_and_patches",
            side_effect=split_targets,
        ):
            preview = _ready_preview(workflow, "variant")

        expected_keys = {
            build_base_note_key(
                trad=target,
                simp="",
                pos_key="verb",
                pinyin=DEFAULT_READING,
            )
            for target in ("variant", "supported")
        }
        self.assertIn("additional target families", preview.disabled_reason)
        self.assertEqual(
            {
                entry.note_key
                for entry in preview.card_state_snapshot.unsplit_cards
                if entry.card_state is SelectiveCardState.NEW and entry.is_target
            },
            expected_keys,
        )
        self.assertEqual(repository.suspension_calls, [])

    def test_missing_canonical_fails_closed_for_unstable_template_identity(
        self,
    ) -> None:
        repository = _FakeRepository()
        workflow = _workflow(
            repository,
            language_pack=_MissingCanonicalLanguagePack(),
            card_template=_DefinitionDependentKeyTemplate(),
        )

        def split_targets(term, _primary, bundles):
            if term == "variant":
                return (
                    [],
                    [
                        AltFormPatch(
                            term="variant",
                            canonical_candidates=("supported",),
                        )
                    ],
                )
            return bundles, []

        with (
            patch(
                "anki_builder_app.deck_content.workflows.selective_add_preview."
                "split_dictionary_bundles_and_patches",
                side_effect=split_targets,
            ),
            self.assertRaisesRegex(
                ValueError,
                "target identity cannot be determined before save",
            ),
        ):
            _ready_preview(workflow, "variant")

    def test_mixed_alternate_preview_discloses_patch_and_real_targets(
        self,
    ) -> None:
        canonical_base = build_base_note_key(
            trad="canonical",
            simp="",
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        repository = _FakeRepository(
            index={canonical_base: ExistingNote(note_id=10, card_ids=[110])},
            suspension_states={110: True},
            note_info={
                10: _note_info(10, canonical_base, "canonical", "Verb"),
            },
        )
        pack = _SelectiveLanguagePack()
        real_bundle = pack.dictionary_bundles(
            [],
            TERM,
            TERM,
            SECONDARY,
            TERM,
            DictionarySeed((), DEFAULT_READING),
        )[0]

        with patch(
            "anki_builder_app.deck_content.workflows.selective_add_preview."
            "split_dictionary_bundles_and_patches",
            return_value=(
                [real_bundle],
                [AltFormPatch("variant", ("canonical",))],
            ),
        ):
            preview = _ready_preview(_workflow(repository), "variant")

        self.assertIn("additional target families", preview.disabled_reason)
        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [
                (canonical_base, SelectiveCardState.EXISTING_SUSPENDED),
                (_base_key(DEFAULT_READING), SelectiveCardState.NEW),
            ],
        )
        self.assertEqual(repository.suspension_calls, [(110,)])

    def test_equivalent_note_key_aliases_for_different_notes_fail_closed(
        self,
    ) -> None:
        pack = _SameScriptLanguagePack()
        base_key = build_base_note_key(
            trad=TERM,
            simp=TERM,
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        sense_key = build_sense_note_key(base_key, 1)
        aliases = equivalent_sense_note_keys(sense_key)
        self.assertGreaterEqual(len(aliases), 2)
        repository = _FakeRepository(
            index={
                aliases[0]: ExistingNote(note_id=1, card_ids=[11]),
                aliases[1]: ExistingNote(note_id=2, card_ids=[22]),
            },
            suspension_states={11: False, 22: True},
        )

        with self.assertRaisesRegex(
            AnkiConflictError,
            "multiple existing Anki notes match equivalent note keys",
        ):
            _ready_preview(_workflow(repository, language_pack=pack), TERM)

        self.assertEqual(repository.suspension_calls, [])

    def test_equivalent_note_key_aliases_for_one_note_are_accepted(self) -> None:
        pack = _SameScriptLanguagePack()
        base_key = build_base_note_key(
            trad=TERM,
            simp=TERM,
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        sense_key = build_sense_note_key(base_key, 1)
        aliases = equivalent_sense_note_keys(sense_key)
        self.assertGreaterEqual(len(aliases), 2)
        repository = _FakeRepository(
            index={
                aliases[0]: ExistingNote(note_id=1, card_ids=[11]),
                aliases[1]: ExistingNote(note_id=1, card_ids=[11]),
            },
            suspension_states={11: False},
        )

        preview = _ready_preview(_workflow(repository, language_pack=pack), TERM)

        self.assertIs(
            preview.option_by_id("b0:s1").card_state,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )
        self.assertEqual(len(preview.card_state_snapshot.split_cards), 2)
        self.assertEqual(
            len(preview.card_state_snapshot.existing_split_cards),
            1,
        )
        self.assertTrue(
            preview.card_state_snapshot.existing_split_cards[0].is_target
        )
        self.assertFalse(
            any(
                not entry.is_target
                for entry in preview.card_state_snapshot.split_cards
            )
        )
        self.assertEqual(repository.suspension_calls, [(11,)])

    def test_definition_lookup_replaces_stale_state_with_exact_target(self) -> None:
        noun_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="noun",
            pinyin=DEFAULT_READING,
        )
        repository = _FakeRepository(
            index={noun_key: ExistingNote(note_id=1, card_ids=[11])},
            suspension_states={11: True},
        )
        result = DefinitionLookupResult(
            status="ok",
            decision="accept",
            definition_en="An evidence-backed definition.",
            part_of_speech="Noun",
        )
        preview = _empty_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="stale-key",
                        label="Old family",
                        card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                )
            )
        )

        workflow = _workflow(
            repository,
            definition_provider=_DefinitionProvider(result),
        )
        enriched = workflow.lookup_definition(preview, bundle_pronunciations={})
        self.assertIs(enriched.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        enriched = workflow.refresh_card_states(enriched)

        self.assertIs(enriched.definition_lookup, result)
        self.assertEqual(enriched.card_state_snapshot.split_cards, ())
        self.assertEqual(
            [entry.note_key for entry in enriched.card_state_snapshot.unsplit_cards],
            [noun_key],
        )
        self.assertIs(
            enriched.card_state_snapshot.unsplit_cards[0].card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )

    def test_failed_definition_refresh_clears_stale_target_state(self) -> None:
        stale = SelectiveCardStateSnapshot(
            unsplit_cards=(
                SelectiveCardStateEntry(
                    note_key="stale-key",
                    label="Old family",
                    card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                ),
            )
        )
        preview = _empty_preview(snapshot=stale)

        enriched = _workflow(
            _FakeRepository(index={}, suspension_states={}),
            definition_provider=_DefinitionProvider(
                DefinitionLookupResult(status="empty")
            ),
        ).lookup_definition(preview, bundle_pronunciations={})

        self.assertEqual(
            enriched.card_state_snapshot,
            SelectiveCardStateSnapshot(status=SelectiveCardStatus.PENDING),
        )

    def test_custom_definition_pos_replaces_the_previous_target_identity(self) -> None:
        adjective_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="adjective",
            pinyin=DEFAULT_READING,
        )
        repository = _FakeRepository(
            index={adjective_key: ExistingNote(note_id=2, card_ids=[22])},
            suspension_states={22: False},
        )
        preview = _empty_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="old-noun-key",
                        label="Noun family",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                )
            )
        )

        workflow = _workflow(repository)
        enriched = workflow.apply_custom_definition(
            preview,
            DefinitionOverride(
                definition="A reviewed adjective definition.",
                part_of_speech="Adjective",
            ),
            bundle_index=None,
            bundle_pronunciations={},
        )

        enriched = workflow.refresh_card_states(enriched)
        self.assertEqual(enriched.definition_override.part_of_speech, "Adjective")
        self.assertEqual(
            [entry.note_key for entry in enriched.card_state_snapshot.unsplit_cards],
            [adjective_key],
        )
        self.assertIs(
            enriched.card_state_snapshot.unsplit_cards[0].card_state,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )

    def test_custom_draft_keeps_reviewed_reading_and_existing_target_requires_edit(self) -> None:
        selected_key = _base_key(ALTERNATE_READING)
        repository = _FakeRepository(
            index={selected_key: ExistingNote(note_id=2, card_ids=[22])},
            suspension_states={22: True},
        )
        workflow = _workflow(repository)

        custom = workflow.apply_custom_definition(
            workflow.build_preview(TERM),
            DefinitionOverride(definition="A reviewed verb definition.", part_of_speech="Verb"),
            bundle_index=0, bundle_pronunciations={0: ALTERNATE_READING},
        )
        self.assertIs(custom.card_state_snapshot.status, SelectiveCardStatus.PENDING)
        captured = workflow.refresh_card_states(custom, bundle_pronunciations={0: ALTERNATE_READING})
        self.assertIn("/edit", custom_definition_bundle_block_reason(captured, 0))

    def test_custom_definition_replaces_only_the_selected_new_family(self) -> None:
        verb_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="verb-reading",
        )
        repository = _FakeRepository(
            index={verb_key: ExistingNote(note_id=2, card_ids=[22])},
            suspension_states={22: False},
        )
        workflow = _workflow(
            repository,
            language_pack=_MultiPosLanguagePack(),
        )
        preview = _ready_preview(workflow, TERM)
        original_verb = tuple(
            option for option in preview.options if option.bundle_index == 1
        )

        enriched = workflow.apply_custom_definition(
            preview,
            DefinitionOverride(
                "1. portrayal; portraiture\n2) realistic representation",
                source="",
                part_of_speech="Verb",
                definition_flag="reviewed",
            ),
            bundle_index=0,
            bundle_pronunciations={},
        )

        self.assertEqual(custom_definition_bundle_indices(enriched), (0, 1))
        scoped = enriched.bundle_definition_overrides[0]
        self.assertEqual(scoped.bundle_index, 0)
        self.assertEqual(scoped.override.part_of_speech, "Noun")
        self.assertEqual(scoped.override.source, "custom")
        self.assertEqual(scoped.override.definition_flag, "reviewed")
        self.assertEqual(
            scoped.definitions,
            ("portrayal; portraiture", "realistic representation"),
        )
        custom_options = tuple(
            option for option in enriched.options if option.bundle_index == 0
        )
        self.assertEqual(
            [option.option_id for option in custom_options],
            ["b0:custom:s1", "b0:custom:s2"],
        )
        self.assertEqual(
            [option.definition for option in custom_options],
            ["portrayal; portraiture", "realistic representation"],
        )
        self.assertEqual(
            [option.note_key for option in custom_options],
            [
                build_sense_note_key(custom_options[0].base_note_key, 1),
                build_sense_note_key(custom_options[0].base_note_key, 2),
            ],
        )
        enriched = workflow.refresh_card_states(enriched)
        self.assertEqual(
            tuple(option for option in enriched.options if option.bundle_index == 1),
            original_verb,
        )
        self.assertEqual(len(enriched.card_state_snapshot.unsplit_cards), 2)
        existing_verb = next(
            entry
            for entry in enriched.card_state_snapshot.unsplit_cards
            if entry.note_key == verb_key
        )
        self.assertIs(
            existing_verb.card_state,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )

    def test_one_custom_sense_keeps_the_family_base_note_key(self) -> None:
        workflow = _workflow(
            _FakeRepository(),
            language_pack=_MultiPosLanguagePack(),
        )

        enriched = workflow.apply_custom_definition(
            workflow.build_preview(TERM),
            DefinitionOverride("one authoritative sense"),
            bundle_index=0,
            bundle_pronunciations={},
        )

        option = next(
            option for option in enriched.options if option.bundle_index == 0
        )
        self.assertEqual(option.note_key, option.base_note_key)
        self.assertEqual(option.option_id, "b0:custom:s1")

    def test_custom_senses_follow_a_later_bundle_reading_choice(self) -> None:
        workflow = _workflow(_FakeRepository())
        enriched = workflow.apply_custom_definition(
            workflow.build_preview(TERM),
            DefinitionOverride("first custom sense\nsecond custom sense"),
            bundle_index=0,
            bundle_pronunciations={},
        )

        refreshed = workflow.refresh_card_states(
            enriched,
            bundle_pronunciations={0: ALTERNATE_READING},
        )

        custom_options = tuple(
            option
            for option in refreshed.options
            if option.bundle_index == 0
        )
        self.assertEqual(
            {option.pronunciation for option in custom_options},
            {ALTERNATE_READING},
        )
        self.assertEqual(
            {
                tuple(choice.value for choice in option.pronunciation_options)
                for option in custom_options
            },
            {(ALTERNATE_READING,)},
        )
        self.assertEqual(
            {option.base_note_key for option in custom_options},
            {_base_key(ALTERNATE_READING)},
        )
        self.assertEqual(
            [
                entry.note_key
                for entry in refreshed.card_state_snapshot.unsplit_cards
            ],
            [_base_key(ALTERNATE_READING)],
        )

    def test_definition_target_dedupes_legacy_sibling_aliases(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=TERM,
            pos_key="verb",
            pinyin=DEFAULT_READING,
        )
        sibling_aliases = equivalent_sense_note_keys(
            build_sense_note_key(base_key, 3)
        )
        self.assertGreaterEqual(len(sibling_aliases), 2)
        repository = _FakeRepository(
            index={
                sibling_aliases[0]: ExistingNote(note_id=3, card_ids=[33]),
                sibling_aliases[1]: ExistingNote(note_id=3, card_ids=[33]),
            },
            suspension_states={33: True},
        )
        preview = replace(_empty_preview(), secondary=TERM)

        workflow = _workflow(repository)
        enriched = workflow.apply_custom_definition(
            preview,
            DefinitionOverride(
                definition="A reviewed verb definition.",
                part_of_speech="Verb",
            ),
            bundle_index=None,
            bundle_pronunciations={},
        )

        enriched = workflow.refresh_card_states(enriched)
        self.assertEqual(len(enriched.card_state_snapshot.split_cards), 1)
        sibling = enriched.card_state_snapshot.split_cards[0]
        self.assertFalse(sibling.is_target)
        self.assertIs(
            sibling.card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertEqual(repository.suspension_calls, [(33,)])

    def test_pronunciation_refresh_recaptures_exact_split_and_unsplit_targets(
        self,
    ) -> None:
        selected_base = _base_key(ALTERNATE_READING)
        selected_sense = build_sense_note_key(selected_base, 1)
        repository = _FakeRepository(
            index={
                selected_base: ExistingNote(note_id=1, card_ids=[11]),
                selected_sense: ExistingNote(note_id=2, card_ids=[22]),
            },
            suspension_states={11: False, 22: True},
        )
        workflow = _workflow(repository)
        preview = _ready_preview(workflow, TERM)

        refreshed = workflow.refresh_card_states(
            preview,
            bundle_pronunciations={0: ALTERNATE_READING},
            sense_pronunciations={"b0:s1": ALTERNATE_READING},
        )

        self.assertTrue(
            all(
                entry.card_state is SelectiveCardState.NEW
                for entry in preview.card_state_snapshot.split_cards
                + preview.card_state_snapshot.unsplit_cards
            )
        )
        refreshed_first = refreshed.option_by_id("b0:s1")
        self.assertEqual(refreshed_first.note_key, selected_sense)
        self.assertIs(
            refreshed_first.card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertEqual(
            [
                (entry.note_key, entry.card_state, entry.is_target)
                for entry in refreshed.card_state_snapshot.unsplit_cards
            ],
            [
                (
                    selected_base,
                    SelectiveCardState.EXISTING_UNSUSPENDED,
                    True,
                ),
                (_base_key(DEFAULT_READING), SelectiveCardState.NEW, False),
            ],
        )
        self.assertEqual(repository.suspension_calls, [(22, 11)])

    def test_sense_reading_captures_non_target_unsplit_family_conflict(
        self,
    ) -> None:
        selected_base = _base_key(ALTERNATE_READING)
        repository = _FakeRepository(
            index={selected_base: ExistingNote(note_id=1, card_ids=[11])},
            suspension_states={11: True},
        )
        workflow = _workflow(repository)

        refreshed = workflow.refresh_card_states(
            workflow.build_preview(TERM),
            bundle_pronunciations={},
            sense_pronunciations={"b0:s1": ALTERNATE_READING},
        )

        conflict = next(
            entry
            for entry in refreshed.card_state_snapshot.unsplit_cards
            if entry.note_key == selected_base
        )
        self.assertFalse(conflict.is_target)
        self.assertIs(
            conflict.card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertIn(ALTERNATE_READING, conflict.label)
        self.assertIn("verb", conflict.label)
        self.assertEqual(repository.suspension_calls[-1], (11,))

    def test_rebuild_preview_replaces_dictionary_state_with_exact_source_note(
        self,
    ) -> None:
        source_key = _base_key(DEFAULT_READING)
        repository = _FakeRepository(
            index={source_key: ExistingNote(note_id=99, card_ids=[990])},
            suspension_states={990: False, 420: False, 421: True},
            note_cards={42: [420, 421]},
        )
        sessions = _FakeRepositorySessions(repository)
        workflow = _workflow(repository, sessions=sessions)
        state = NoteEditState(
            note_id=42,
            note_key=source_key,
            revision="current",
            fields={
                "NoteKey": source_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": DEFAULT_READING,
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        preview = workflow.build_rebuild_preview(state)

        self.assertEqual(sessions.open_count, 2)
        self.assertEqual(repository.note_card_calls, [42])
        self.assertEqual(repository.suspension_calls, [(990,), (420, 421)])
        self.assertEqual(len(preview.card_state_snapshot.unsplit_cards), 1)
        source = preview.card_state_snapshot.unsplit_cards[0]
        self.assertEqual(source.note_key, source_key)
        self.assertIs(source.card_state, SelectiveCardState.EXISTING_MIXED)

    def test_rebuild_preview_retains_other_unsplit_target_families(self) -> None:
        source_key = _base_key(DEFAULT_READING)
        other_key = _base_key(ALTERNATE_READING)
        repository = _FakeRepository(
            index={
                source_key: ExistingNote(note_id=42, card_ids=[420]),
                other_key: ExistingNote(note_id=77, card_ids=[770]),
            },
            suspension_states={420: False, 770: True},
        )
        class TwoReadingFamilies(_SelectiveLanguagePack):
            def dictionary_bundles(self, *args):
                bundle = super().dictionary_bundles(*args)[0]
                return [bundle, replace(bundle, pronunciation=ALTERNATE_READING)]

        workflow = _workflow(repository, language_pack=TwoReadingFamilies())
        state = NoteEditState(
            note_id=42,
            note_key=source_key,
            revision="current",
            fields={
                "NoteKey": source_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": DEFAULT_READING,
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        preview = workflow.build_rebuild_preview(state)

        self.assertEqual(
            [entry.note_key for entry in preview.card_state_snapshot.unsplit_cards],
            [source_key, other_key],
        )
        self.assertEqual(preview.card_state_snapshot.unsplit_cards[0].note_id, 42)
        self.assertEqual(preview.card_state_snapshot.unsplit_cards[1].note_id, 77)

    def test_incomplete_suspension_snapshot_fails_closed(self) -> None:
        sense_key = build_sense_note_key(_base_key(DEFAULT_READING), 1)
        repository = _FakeRepository(
            index={sense_key: ExistingNote(note_id=1, card_ids=[11, 12])},
            suspension_states={11: False},
        )

        with self.assertRaisesRegex(
            ValueError, "existing card suspension state is incomplete"
        ):
            _ready_preview(_workflow(repository), TERM)

        self.assertEqual(repository.suspension_calls, [(11, 12)])


def _ready_preview(workflow: SelectiveSensePreviewWorkflow, term: str) -> SelectiveAddPreview:
    return workflow.refresh_card_states(workflow.build_preview(term))


def _evidence(index: int, text: str) -> DefinitionEvidenceSentence:
    return DefinitionEvidenceSentence(
        index=index,
        lookup_term="test",
        zh=text,
        translation="",
        source="zhwiki",
        source_id=str(index),
        ref="",
        score=1.0,
        example_source="zhwiki",
        example_flag="",
    )


def _base_key(pronunciation: str) -> str:
    return build_base_note_key(
        trad=TERM,
        simp=SECONDARY,
        pos_key="verb",
        pinyin=pronunciation,
    )


def _empty_preview(
    *,
    snapshot: SelectiveCardStateSnapshot | None = None,
) -> SelectiveAddPreview:
    return SelectiveAddPreview(
        raw_term=TERM,
        term=TERM,
        primary=TERM,
        secondary=SECONDARY,
        matched_term=TERM,
        entries=(),
        seed_definitions=(),
        seed_pronunciation=DEFAULT_READING,
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=(),
        card_state_snapshot=snapshot or SelectiveCardStateSnapshot(),
    )


def _workflow(
    repository: "_FakeRepository",
    *,
    sessions: "_FakeRepositorySessions | None" = None,
    definition_provider: "_DefinitionProvider | None" = None,
    language_pack: "LanguagePack | None" = None,
    card_template: "ChineseVocabTemplate | None" = None,
) -> SelectiveSensePreviewWorkflow:
    return SelectiveSensePreviewWorkflow(
        repository_sessions=sessions or _FakeRepositorySessions(repository),
        card_template=card_template or ChineseVocabTemplate(),
        language_pack=language_pack or _SelectiveLanguagePack(),
        definition_lookup_provider=(
            definition_provider
            or _DefinitionProvider(DefinitionLookupResult(status="disabled"))
        ),
        example_difficulty="advanced",
    )


def _note_info(
    note_id: int,
    note_key: str,
    primary: str,
    part_of_speech: str,
) -> dict:
    return {
        "noteId": note_id,
        "modelName": "Chinese JSON Vocab+++",
        "fields": {
            "NoteKey": {"value": note_key},
            "Traditional": {"value": primary},
            "Simplified": {"value": ""},
            "AltForms": {"value": ""},
            "POS": {"value": part_of_speech},
            "Pinyin": {"value": DEFAULT_READING},
        },
        "tags": [],
        "cards": [],
    }


class _SelectiveLanguagePack(LanguagePack):
    pack_id = "test"

    def lookup_terms(self, word: str) -> list[str]:
        return [word]

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        del policy
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(
                matched_term=term,
                entries=({"traditional": TERM, "simplified": SECONDARY},),
                kind="exact",
            ),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        del term, entry_rows, matched_term
        return DictionaryForms(TERM, SECONDARY)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        del primary, secondary, term
        return DictionarySeed(
            definitions=(),
            pronunciation=DEFAULT_READING,
            part_of_speech_label=part_of_speech_label,
        )

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        del entry_rows, term, primary, secondary, matched_term
        pronunciation_options = (
            PronunciationOption(DEFAULT_READING),
            PronunciationOption(ALTERNATE_READING),
        )
        return [
            DictionaryBundle(
                part_of_speech_key="verb",
                part_of_speech_label="Verb",
                definitions=("first definition", "second definition"),
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="https://example.invalid/dictionary",
                pronunciation_options=pronunciation_options,
            )
        ]

    def usage_notes(
        self,
        bundles: list[DictionaryBundle],
        primary: str,
        term: str,
    ) -> str:
        del bundles, primary, term
        return ""

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        del term, primary, secondary
        return []

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        del term, primary, secondary, alternate_forms
        return []

    def canonical_lookup_term(self, term: str) -> str:
        return term

    def secondary_form(self, term: str) -> str:
        del term
        return SECONDARY

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        del primary
        return pronunciation

    def example_lookup_terms(
        self,
        primary: str,
        secondary: str,
        term: str,
    ) -> list[str]:
        return [value for value in (primary, secondary, term) if value]


class _MultiPosLanguagePack(_SelectiveLanguagePack):
    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        del entry_rows, term, primary, secondary, matched_term, seed
        return [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("first noun", "second noun"),
                example_text="",
                pronunciation="noun-reading",
                source_url="https://example.invalid/noun",
                pronunciation_options=(PronunciationOption("noun-reading"),),
            ),
            DictionaryBundle(
                part_of_speech_key="verb",
                part_of_speech_label="Verb",
                definitions=("one verb",),
                example_text="",
                pronunciation="verb-reading",
                source_url="https://example.invalid/verb",
                pronunciation_options=(PronunciationOption("verb-reading"),),
            ),
        ]


class _MissingCanonicalLanguagePack(_SelectiveLanguagePack):
    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        del policy
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(
                matched_term=term,
                entries=({"traditional": term, "simplified": ""},),
                kind="exact",
            ),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        del entry_rows, matched_term
        return DictionaryForms(term, "")

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        del primary, secondary, part_of_speech_label
        return DictionarySeed(
            definitions=(("supported definition",) if term == "supported" else ()),
            pronunciation=DEFAULT_READING,
        )

    def secondary_form(self, term: str) -> str:
        del term
        return ""


class _SameScriptLanguagePack(_SelectiveLanguagePack):
    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        del term, entry_rows, matched_term
        return DictionaryForms(TERM, TERM)


class _DefinitionDependentKeyTemplate(ChineseVocabTemplate):
    def render_candidate_fields(self, data):
        fields = super().render_candidate_fields(data)
        if data.definitions:
            fields["NoteKey"] += "-definition-dependent"
        return fields


class _DefinitionProvider:
    def __init__(self, result: DefinitionLookupResult) -> None:
        self.result = result

    def lookup(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms,
        deadline_monotonic: float | None = None,
    ) -> DefinitionLookupResult:
        del (
            term,
            primary,
            secondary,
            part_of_speech,
            lookup_terms,
            deadline_monotonic,
        )
        return self.result


class _FakeRepositorySessions:
    def __init__(self, repository: "_FakeRepository") -> None:
        self.repository = repository
        self.open_count = 0

    @contextmanager
    def open(self):
        self.open_count += 1
        yield self.repository


class _FakeRepository:
    def __init__(
        self,
        *,
        index: dict[str, ExistingNote] | None = None,
        suspension_states: dict[int, bool] | None = None,
        note_info: dict[int, dict] | None = None,
        note_cards: dict[int, list[int]] | None = None,
    ) -> None:
        self.profile = SimpleNamespace(
            profile_id="profile-test",
            resolved_lookup_deck_name="Deck",
            deck_name="Deck",
        )
        self.index = dict(index or {})
        self.suspension_states = dict(suspension_states or {})
        self.note_info = dict(note_info or {})
        self.note_cards = dict(note_cards or {})
        self.suspension_calls: list[tuple[int, ...]] = []
        self.note_card_calls: list[int] = []

    def find_existing_notes(
        self,
        *,
        note_keys=(),
        note_key_prefixes=(),
        deck_name=None,
    ) -> dict[str, ExistingNote]:
        del note_keys, note_key_prefixes, deck_name
        return dict(self.index)

    def card_suspension_states(self, card_ids: list[int]) -> dict[int, bool]:
        self.suspension_calls.append(tuple(card_ids))
        return {
            card_id: self.suspension_states[card_id]
            for card_id in card_ids
            if card_id in self.suspension_states
        }

    def note_card_ids(self, note_id: int) -> list[int]:
        self.note_card_calls.append(note_id)
        if note_id in self.note_cards:
            return list(self.note_cards[note_id])
        for existing in self.index.values():
            if existing.note_id == note_id:
                return list(existing.card_ids)
        return []

    def find_note_ids_by_model_field(
        self,
        field_name: str,
        value: str,
        *,
        cross_deck: bool = False,
    ) -> list[int]:
        del cross_deck
        return [
            note_id
            for note_id, row in self.note_info.items()
            if _field_value(row, field_name) == value
        ]

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        return [self.note_info[note_id] for note_id in note_ids]


def _field_value(row: dict, field_name: str) -> str:
    field = (row.get("fields") or {}).get(field_name, "")
    if isinstance(field, dict):
        return str(field.get("value") or "")
    return str(field)


class PreviewAnkiLaneBoundaryTests(unittest.TestCase):
    def test_preview_finishes_dictionary_work_before_opening_anki_session(
        self,
    ) -> None:
        events: list[str] = []
        language_pack = SelectiveLanguagePack()
        dictionary_bundles = language_pack.dictionary_bundles

        def record_dictionary_bundles(*args, **kwargs):
            events.append("dictionary_bundles")
            return dictionary_bundles(*args, **kwargs)

        workflow = selective_workflows(
            language_pack=language_pack,
            repository_session_events=events,
        )
        with patch.object(
            language_pack,
            "dictionary_bundles",
            side_effect=record_dictionary_bundles,
        ):
            _ready_preview(workflow.preview, TERM)

        self.assertEqual(events, ["dictionary_bundles", "repository_open"])
        self.assertEqual(workflow.repository_sessions.open_count, 1)

    def test_alternate_form_patch_preview_captures_anki_state(self) -> None:
        workflow = selective_workflows()

        preview = _ready_preview(workflow.preview, "patch")

        self.assertTrue(preview.disabled_reason)
        self.assertIs(
            preview.split_eligibility_code,
            SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )
        self.assertEqual(workflow.repository_sessions.open_count, 1)


if __name__ == "__main__":
    unittest.main()
