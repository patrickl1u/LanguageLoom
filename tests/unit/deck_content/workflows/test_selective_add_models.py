"""Tests for interface-neutral selective sense card workflows."""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    SelectiveSenseOption,
    custom_selective_example_candidate,
    selection_with_auto_split_example,
    selection_with_auto_split_example_candidates,
    selection_with_custom_auto_split_example,
    selective_part_of_speech_key,
)
from anki_builder_app.languages import PronunciationOption


class SelectiveAddModelsTests(unittest.TestCase):
    def test_card_state_snapshot_freezes_input_and_rejects_invalid_note_keys(
        self,
    ) -> None:
        entry = SelectiveCardStateEntry(
            note_key="base:sense-1",
            label="Noun sense 1",
            card_state=SelectiveCardState.NEW,
        )
        mutable_entries = [entry]

        snapshot = SelectiveCardStateSnapshot(split_cards=mutable_entries)  # type: ignore[arg-type]
        mutable_entries.clear()

        self.assertEqual(snapshot.split_cards, (entry,))
        with self.assertRaises(FrozenInstanceError):
            snapshot.split_cards = ()  # type: ignore[misc]
        with self.assertRaisesRegex(ValueError, "split card state requires a note key"):
            SelectiveCardStateSnapshot(
                split_cards=(
                    SelectiveCardStateEntry(
                        note_key="  ",
                        label="Noun sense",
                        card_state=SelectiveCardState.NEW,
                    ),
                )
            )
        with self.assertRaisesRegex(
            ValueError, "unsplit card state contains duplicate notes"
        ):
            SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="base",
                        label="Noun family",
                        card_state=SelectiveCardState.NEW,
                    ),
                    SelectiveCardStateEntry(
                        note_key="base",
                        label="Noun family",
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                )
            )

    def test_card_state_snapshot_and_preview_predicates_include_full_family(
        self,
    ) -> None:
        new_target = SelectiveCardStateEntry(
            note_key="base:sense-1",
            label="Verb sense 1",
            card_state=SelectiveCardState.NEW,
            option_id="s1",
            blocks_direct_write=True,
        )
        orphan = SelectiveCardStateEntry(
            note_key="base:sense-3",
            label="Verb sense 3",
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
            is_target=False,
            blocks_direct_write=True,
        )
        new_unsplit = SelectiveCardStateEntry(
            note_key="base:new",
            label="Adjective family",
            card_state=SelectiveCardState.NEW,
        )
        existing_unsplit = SelectiveCardStateEntry(
            note_key="base",
            label="Verb family",
            card_state=SelectiveCardState.EXISTING_NO_CARDS,
        )
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(new_target, orphan),
            unsplit_cards=(new_unsplit, existing_unsplit),
        )
        preview = _preview(card_state_snapshot=snapshot)

        self.assertEqual(snapshot.existing_split_cards, (orphan,))
        self.assertEqual(snapshot.existing_unsplit_cards, (existing_unsplit,))
        self.assertTrue(snapshot.has_existing_cards)
        self.assertTrue(preview.has_existing_split_cards)
        self.assertTrue(preview.has_existing_unsplit_cards)
        self.assertTrue(preview.has_existing_cards)
        self.assertTrue(preview.has_blocking_split_cards)

        new_only = _preview(
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(new_target,),
                unsplit_cards=(new_unsplit,),
            )
        )
        self.assertFalse(new_only.has_existing_cards)
        self.assertFalse(new_only.has_blocking_split_cards)

    def test_only_new_card_state_does_not_exist(self) -> None:
        self.assertFalse(SelectiveCardState.NEW.exists)
        for state in (
            SelectiveCardState.EXISTING_UNSUSPENDED,
            SelectiveCardState.EXISTING_SUSPENDED,
            SelectiveCardState.EXISTING_MIXED,
            SelectiveCardState.EXISTING_NO_CARDS,
        ):
            with self.subTest(state=state):
                self.assertTrue(state.exists)

    def test_custom_part_of_speech_key_uses_canonical_note_key_normalization(
        self,
    ) -> None:
        self.assertEqual(
            selective_part_of_speech_key(" Proper_Noun "),
            "proper-noun",
        )

    def test_sense_option_retains_workflow_state_without_presentation(self) -> None:
        option = _option(
            definition="A" * 120,
            part_of_speech="Transitive verb",
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
        )

        self.assertIs(option.card_state, SelectiveCardState.EXISTING_SUSPENDED)
        self.assertTrue(option.card_state.exists)
        self.assertEqual(option.pos_label, "Transitive verb")
        self.assertEqual(option.definition, "A" * 120)

    def test_preview_detects_missing_definition_and_requires_exact_option_ids(
        self,
    ) -> None:
        preview = _preview()

        self.assertTrue(preview.needs_definition_lookup)
        with self.assertRaises(KeyError):
            preview.option_by_id("missing")

        option = _option()
        populated = _preview(options=(option,))

        self.assertFalse(populated.needs_definition_lookup)
        self.assertIs(populated.option_by_id(option.option_id), option)

    def test_schedule_summary_exposes_scheduler_facts(self) -> None:
        summary = CardScheduleSummary(
            note_id=1,
            card_ids=(10, 11),
            studied=True,
            total_reps=8,
            max_interval=21,
        )

        self.assertEqual(summary.card_count, 2)
        self.assertTrue(summary.studied)
        self.assertEqual(summary.total_reps, 8)
        self.assertEqual(summary.max_interval, 21)

    def test_custom_example_candidate_normalizes_user_input(self) -> None:
        candidate = custom_selective_example_candidate(
            "bundle-0:sense-1",
            "  example text  ",
            "  operator  ",
        )

        self.assertEqual(candidate.option_id, "bundle-0:sense-1:custom")
        self.assertEqual(candidate.text, "example text")
        self.assertEqual(candidate.source_label, "operator")
        self.assertEqual(candidate.source_filter, "custom")
        self.assertEqual(candidate.example_source, "operator")

    def test_selection_tracks_page_choices_in_preview_order(self) -> None:
        preview = _preview(
            options=(_option("s1", 1), _option("s2", 2), _option("s3", 3))
        )
        selection = SelectiveSenseSelection(preview).with_page_selection(
            ("s1", "s2"),
            ("s2",),
        )
        selection = selection.with_page_selection(("s3",), ("s3",))

        self.assertEqual(selection.selected_option_ids, ("s2", "s3"))
        self.assertEqual(selection.with_page(99, page_size=2).page, 1)
        self.assertEqual(selection.with_page(-1, page_size=2).page, 0)
        with self.assertRaisesRegex(ValueError, "outside the current page"):
            selection.with_page_selection(("s1",), ("s2",))
        with self.assertRaisesRegex(ValueError, "unknown sense"):
            selection.with_page_selection(("missing",), ())
        with self.assertRaisesRegex(ValueError, "page_size"):
            selection.with_page(0, page_size=0)

    def test_selection_owns_example_choice_custom_definition_and_generation(
        self,
    ) -> None:
        preview = _preview(options=(_option("s1", 1), _option("s2", 2)))
        first = _candidate("s1:first", "first")
        second = _candidate("s2:first", "second")
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=("s1", "s2"),
        ).begin_examples({"s1": (first,), "s2": (second,)})

        selection = selection.choose_example(first.option_id)
        self.assertEqual(selection.index, 1)
        self.assertIs(selection.selected_examples["s1"], first)
        with self.assertRaisesRegex(ValueError, "not available"):
            selection.choose_example("missing")

        selection = selection.with_custom_example("  custom sentence  ", "  operator  ")
        self.assertEqual(selection.selected_examples["s2"].text, "custom sentence")
        self.assertEqual(
            selection.current_examples(limit=1)[0].source_label, "operator"
        )
        selection = selection.with_definition_override(
            DefinitionOverride(definition=" custom definition ", source=" operator ")
        )
        self.assertEqual(
            selection.definition_override_map["s2"].definition, "custom definition"
        )
        generated = (_candidate("s2:generated", "generated"),)
        selection = selection.with_generated_examples(generated)
        self.assertEqual(selection.current_examples(limit=25), generated)
        self.assertNotIn("s2", selection.selected_examples)
        selection = selection.choose_example(generated[0].option_id)
        self.assertTrue(selection.complete)

    def test_auto_split_example_override_targets_one_sense_by_immutable_id(
        self,
    ) -> None:
        preview = _preview(options=(_option("s1", 1), _option("s2", 2)))
        first = _candidate("s1:auto", "Current sentence")
        sibling = _candidate("s2:auto", "Sibling sentence")
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=("s1", "s2"),
            example_groups=(("s1", (first,)), ("s2", (sibling,))),
            chosen_examples=(("s1", first), ("s2", sibling)),
            index=1,
            preserve_option_id="s2",
        )
        duplicate = _candidate("s1:duplicate", "  CURRENT\u3000SENTENCE ")
        duplicate_sibling = _candidate("s1:sibling", " sibling sentence ")
        alternative = _candidate("s1:alternative", "Better sentence")

        published = selection_with_auto_split_example_candidates(
            selection,
            option_id="s1",
            candidates=(duplicate, duplicate_sibling, alternative),
        )

        self.assertEqual(
            published.examples_by_option["s1"],
            (first, alternative),
        )
        self.assertEqual(published.examples_by_option["s2"], (sibling,))
        self.assertEqual(published.selected_examples, selection.selected_examples)
        self.assertEqual(published.index, 1)
        self.assertEqual(published.preserve_option_id, "s2")
        republished = selection_with_auto_split_example_candidates(
            published,
            option_id="s1",
            candidates=(_candidate("s1:auto", "Different sentence"),),
        )
        self.assertEqual(republished.examples_by_option["s1"], (first, alternative))

        selected = selection_with_auto_split_example(
            published,
            option_id="s1",
            example_id=alternative.option_id,
        )

        self.assertIs(selected.selected_examples["s1"], alternative)
        self.assertIs(selected.selected_examples["s2"], sibling)
        self.assertEqual(selected.index, 1)
        with self.assertRaisesRegex(ValueError, "not available for this sense"):
            selection_with_auto_split_example(
                published,
                option_id="s2",
                example_id=alternative.option_id,
            )

        custom = selection_with_custom_auto_split_example(
            selected,
            option_id="s1",
            sentence="  Operator sentence  ",
            source="  operator  ",
        )
        self.assertEqual(custom.selected_examples["s1"].text, "Operator sentence")
        self.assertEqual(custom.selected_examples["s1"].source_label, "operator")
        self.assertIs(custom.selected_examples["s2"], sibling)

    def test_auto_split_example_override_rejects_sibling_sentence_reuse(
        self,
    ) -> None:
        preview = _preview(options=(_option("s1", 1), _option("s2", 2)))
        first = _candidate("s1:auto", "Current sentence")
        sibling = _candidate("s2:auto", "Sibling sentence")
        duplicate_sibling = _candidate("s1:other", " sibling\u3000sentence ")
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=("s1", "s2"),
            example_groups=(
                ("s1", (first, duplicate_sibling)),
                ("s2", (sibling,)),
            ),
            chosen_examples=(("s1", first), ("s2", sibling)),
        )

        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            selection_with_auto_split_example(
                selection,
                option_id="s1",
                example_id=duplicate_sibling.option_id,
            )
        with self.assertRaisesRegex(ValueError, "reuse a sibling sentence"):
            selection_with_custom_auto_split_example(
                selection,
                option_id="s1",
                sentence=" SIBLING SENTENCE ",
            )

    def test_selection_skip_removes_current_state_and_protects_preserved_sense(
        self,
    ) -> None:
        preview = _preview(options=(_option("s1", 1), _option("s2", 2)))
        first = _candidate("s1:first", "first")
        second = _candidate("s2:first", "second")
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=("s1", "s2"),
        ).begin_examples(
            {"s1": (first,), "s2": (second,)},
            preserve_option_id="s1",
        )
        selection = selection.choose_example(first.option_id)

        skipped = selection.without_current_option()

        self.assertEqual(skipped.selected_option_ids, ("s1",))
        self.assertNotIn("s2", skipped.examples_by_option)
        self.assertEqual(skipped.index, 0)
        with self.assertRaisesRegex(ValueError, "preserving"):
            skipped.without_current_option()

    def test_selection_validates_transition_prerequisites(self) -> None:
        preview = _preview(options=(_option("s1", 1),))
        empty = SelectiveSenseSelection(preview)
        self.assertFalse(empty.complete)
        with self.assertRaisesRegex(ValueError, "select at least one sense"):
            empty.begin_examples({})
        with self.assertRaisesRegex(ValueError, "no senses"):
            _ = empty.current_option_id
        self.assertEqual(empty.with_index(9).index, 0)
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            empty.with_generated_examples(())

        with self.assertRaisesRegex(ValueError, "unknown sense"):
            SelectiveSenseSelection(preview, selected_option_ids=("missing",))
        with self.assertRaisesRegex(ValueError, "preserved sense"):
            SelectiveSenseSelection(preview, preserve_option_id="s1")

        selected = SelectiveSenseSelection(preview, selected_option_ids=("s1",))
        self.assertEqual(selected.with_index(99).index, 0)
        self.assertEqual(selected.with_index(-1).index, 0)
        with self.assertRaisesRegex(ValueError, "must be selected"):
            selected.begin_examples({}, preserve_option_id="missing")
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            selected.begin_examples({}).with_definition_override(
                DefinitionOverride(definition="")
            )
        with self.assertRaisesRegex(ValueError, "custom example cannot be empty"):
            selected.begin_examples({}).with_custom_example("  ")

        replacement = _preview(options=(_option("s2", 2),))
        with self.assertRaisesRegex(ValueError, "removed a selected sense"):
            selected.with_preview(replacement)

        restructured = selected.begin_examples({}).with_restructured_preview(
            replacement
        )
        self.assertIs(restructured.preview, replacement)
        self.assertEqual(restructured.selected_option_ids, ())
        self.assertEqual(restructured.example_groups, ())
        self.assertEqual(restructured.chosen_examples, ())

    def test_selection_rejects_inconsistent_stored_progress(self) -> None:
        preview = _preview(options=(_option("s1", 1), _option("s2", 2)))
        first = _candidate("s1:first", "first")
        other = _candidate("s1:other", "other")

        with self.assertRaisesRegex(ValueError, "example groups contain a duplicate"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                example_groups=(("s1", (first,)), ("s1", (other,))),
            )
        with self.assertRaisesRegex(ValueError, "unselected sense"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                example_groups=(("s2", (first,)),),
            )
        with self.assertRaisesRegex(ValueError, "chosen examples contain a duplicate"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                example_groups=(("s1", (first, other)),),
                chosen_examples=(("s1", first), ("s1", other)),
            )
        with self.assertRaisesRegex(
            ValueError, "chosen examples contain an unselected"
        ):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                chosen_examples=(("s2", other),),
            )
        with self.assertRaisesRegex(ValueError, "not available"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                example_groups=(("s1", (first,)),),
                chosen_examples=(("s1", other),),
            )
        with self.assertRaisesRegex(ValueError, "duplicate sense"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                definition_overrides=(
                    ("s1", DefinitionOverride("first")),
                    ("s1", DefinitionOverride("second")),
                ),
            )
        with self.assertRaisesRegex(ValueError, "overrides contain an unselected"):
            SelectiveSenseSelection(
                preview,
                selected_option_ids=("s1",),
                definition_overrides=(("s2", DefinitionOverride("second")),),
            )

        normalized = SelectiveSenseSelection(
            preview,
            page=-1,
            selected_option_ids=("s2", "s1", "s2"),
        )
        self.assertEqual(normalized.page, 0)
        self.assertEqual(normalized.selected_option_ids, ("s2", "s1"))

    def test_rebuild_selection_groups_schedule_and_selection_state(self) -> None:
        selection = SelectiveSenseSelection(_preview())
        schedule = CardScheduleSummary(note_id=1, card_ids=(10,), studied=True)

        state = RebuildSelectionState("term", schedule, selection)

        self.assertEqual(state.word, "term")
        self.assertIs(state.schedule_summary, schedule)
        self.assertIs(state.selection, selection)


def _option(
    option_id: str = "bundle-0:sense-1",
    sense_index: int = 1,
    *,
    definition: str = "definition",
    part_of_speech: str = "Noun",
    card_state: SelectiveCardState = SelectiveCardState.NEW,
) -> SelectiveSenseOption:
    return SelectiveSenseOption(
        option_id=option_id,
        bundle_index=0,
        sense_index=sense_index,
        pos_key="noun",
        pos_label=part_of_speech,
        definition=definition,
        definition_source="dictionary",
        pronunciation="test",
        pronunciation_options=(PronunciationOption("test"),),
        base_note_key="base",
        note_key="base:sense-1",
        card_state=card_state,
    )


def _candidate(candidate_id: str, text: str) -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        option_id=candidate_id,
        text=text,
        translation="",
        source_label="General",
        source_filter="general",
        example_source="corpus",
        example_flag="BWB",
    )


def _preview(
    *,
    options: tuple[SelectiveSenseOption, ...] = (),
    card_state_snapshot: SelectiveCardStateSnapshot | None = None,
) -> SelectiveAddPreview:
    return SelectiveAddPreview(
        raw_term="test",
        term="test",
        primary="test",
        secondary="",
        matched_term="test",
        entries=(),
        seed_definitions=(),
        seed_pronunciation="",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=options,
        card_state_snapshot=(
            card_state_snapshot
            if card_state_snapshot is not None
            else SelectiveCardStateSnapshot()
        ),
    )


if __name__ == "__main__":
    unittest.main()
