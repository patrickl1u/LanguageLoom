"""Tests for bounded selective-add option formatting."""

from __future__ import annotations

from dataclasses import replace
import unittest

from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardState,
    SelectiveExampleCandidate,
    SplitEligibilityCode,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    example_option_description,
    example_option_label,
    selected_senses_summary,
    selective_has_existing_family_conflict,
    selective_manual_split_block_reason,
    selective_manual_split_blocked_options,
    selective_manual_split_available,
    selective_manual_split_options,
    selective_unsplit_requires_recreate,
    selective_unsplit_write_action,
    selective_write_action,
    selective_write_requires_recreate,
    sense_option_description,
    sense_option_label,
    sense_option_status,
    truncate,
)
from .test_preview import TERM, _preview


class SelectiveAddOptionTests(unittest.TestCase):
    def test_formats_all_exact_card_states(self) -> None:
        option = _preview().options[0]
        expected = {
            SelectiveCardState.NEW: "New",
            SelectiveCardState.EXISTING_UNSUSPENDED: (
                "Existing · Unsuspended"
            ),
            SelectiveCardState.EXISTING_SUSPENDED: "Existing · Suspended",
            SelectiveCardState.EXISTING_MIXED: "Existing · Mixed",
            SelectiveCardState.EXISTING_NO_CARDS: "Existing · No cards",
        }

        for state, label in expected.items():
            with self.subTest(state=state):
                self.assertEqual(
                    sense_option_status(replace(option, card_state=state)),
                    label,
                )

    def test_split_write_action_distinguishes_add_update_and_save(self) -> None:
        options = _preview(source_urls=("", "")).options
        cases = (
            ((), "Add"),
            (
                tuple(
                    replace(option, card_state=SelectiveCardState.NEW)
                    for option in options
                ),
                "Add",
            ),
            (
                tuple(
                    replace(
                        option,
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    )
                    for option in options
                ),
                "Update",
            ),
            (
                (
                    replace(
                        options[0],
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                    replace(
                        options[1],
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
                "Save",
            ),
            (
                tuple(
                    replace(
                        option,
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                    )
                    for option in options
                ),
                "Recreate",
            ),
            (
                (
                    replace(options[0], card_state=SelectiveCardState.NEW),
                    replace(
                        options[1],
                        card_state=SelectiveCardState.EXISTING_MIXED,
                    ),
                ),
                "Save",
            ),
        )

        for selected, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(selective_write_action(selected), expected)

    def test_unsplit_write_action_uses_only_writable_targets(self) -> None:
        base = _preview()
        cases = (
            (
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry("new", SelectiveCardState.NEW),
                    ),
                ),
                "Add",
            ),
            (
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry(
                            "existing",
                            SelectiveCardState.EXISTING_UNSUSPENDED,
                        ),
                    ),
                ),
                "Update",
            ),
            (
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry("new", SelectiveCardState.NEW),
                        _state_entry(
                            "cardless",
                            SelectiveCardState.EXISTING_NO_CARDS,
                        ),
                    ),
                ),
                "Save",
            ),
            (
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry("new", SelectiveCardState.NEW),
                        _state_entry(
                            "existing",
                            SelectiveCardState.EXISTING_SUSPENDED,
                        ),
                        _state_entry(
                            "cardless",
                            SelectiveCardState.EXISTING_NO_CARDS,
                        ),
                    ),
                ),
                "Save",
            ),
            (
                SelectiveCardStateSnapshot(
                    unsplit_cards=(
                        _state_entry(
                            "cardless",
                            SelectiveCardState.EXISTING_NO_CARDS,
                        ),
                    ),
                ),
                "Recreate",
            ),
            (
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            "orphan",
                            SelectiveCardState.EXISTING_MIXED,
                            is_target=False,
                        ),
                    ),
                    unsplit_cards=(
                        _state_entry("target", SelectiveCardState.NEW),
                    ),
                ),
                "Add",
            ),
        )

        for snapshot, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(
                    selective_unsplit_write_action(
                        replace(base, card_state_snapshot=snapshot)
                    ),
                    expected,
                )

    def test_mixed_save_retains_explicit_card_recreation_requirement(self) -> None:
        base = _preview(source_urls=("", ""))
        mixed_options = (
            replace(base.options[0], card_state=SelectiveCardState.NEW),
            replace(
                base.options[1],
                card_state=SelectiveCardState.EXISTING_NO_CARDS,
            ),
        )
        mixed_preview = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    _state_entry("new", SelectiveCardState.NEW),
                    _state_entry(
                        "cardless",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            ),
        )

        self.assertEqual(selective_write_action(mixed_options), "Save")
        self.assertTrue(selective_write_requires_recreate(mixed_options))
        self.assertEqual(selective_unsplit_write_action(mixed_preview), "Save")
        self.assertTrue(selective_unsplit_requires_recreate(mixed_preview))

        third = replace(
            base.options[1],
            option_id="b1:s2-copy",
            note_key=f"{base.options[1].note_key}-copy",
            card_state=SelectiveCardState.EXISTING_NO_CARDS,
        )
        all_three = (
            replace(base.options[0], card_state=SelectiveCardState.NEW),
            replace(
                base.options[1],
                card_state=SelectiveCardState.EXISTING_SUSPENDED,
            ),
            third,
        )
        self.assertEqual(selective_write_action(all_three), "Save")
        self.assertTrue(selective_write_requires_recreate(all_three))

    def test_non_target_cardless_note_does_not_authorize_recreation(self) -> None:
        preview = replace(
            _preview(),
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    _state_entry("target", SelectiveCardState.NEW),
                    _state_entry(
                        "other",
                        SelectiveCardState.EXISTING_NO_CARDS,
                        is_target=False,
                    ),
                ),
            ),
        )

        self.assertEqual(selective_unsplit_write_action(preview), "Add")
        self.assertFalse(selective_unsplit_requires_recreate(preview))

    def test_alternate_patch_cardless_target_authorizes_recreation(self) -> None:
        preview = replace(
            _preview(),
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    _state_entry(
                        "canonical",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
                unsplit_cards=(
                    _state_entry("new-family", SelectiveCardState.NEW),
                ),
            ),
        )

        self.assertEqual(selective_unsplit_write_action(preview), "Save")
        self.assertTrue(selective_unsplit_requires_recreate(preview))

    def test_alternate_patch_action_includes_split_targets(self) -> None:
        base = replace(
            _preview(),
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )
        cases = (
            (
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            "canonical",
                            SelectiveCardState.EXISTING_SUSPENDED,
                        ),
                    ),
                ),
                "Update",
            ),
            (
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            "canonical",
                            SelectiveCardState.EXISTING_SUSPENDED,
                        ),
                    ),
                    unsplit_cards=(
                        _state_entry("unsplit", SelectiveCardState.NEW),
                    ),
                ),
                "Save",
            ),
            (
                SelectiveCardStateSnapshot(
                    split_cards=(
                        _state_entry(
                            "orphan",
                            SelectiveCardState.EXISTING_SUSPENDED,
                            is_target=False,
                        ),
                    ),
                ),
                "Add",
            ),
        )

        for snapshot, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(
                    selective_unsplit_write_action(
                        replace(base, card_state_snapshot=snapshot)
                    ),
                    expected,
                )

    def test_manual_split_routing_uses_exact_base_families(self) -> None:
        base = _preview(source_urls=("", ""))
        noun_base = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="noun",
            pinyin="hu2 po1",
        )
        verb_base = build_base_note_key(
            trad=TERM,
            simp="",
            pos_key="verb",
            pinyin="hu2 po1",
        )
        noun = replace(
            base.options[0],
            base_note_key=noun_base,
            note_key=build_sense_note_key(noun_base, 1),
        )
        verb = replace(
            base.options[1],
            pos_key="verb",
            pos_label="Verb",
            base_note_key=verb_base,
            note_key=build_sense_note_key(verb_base, 1),
        )
        disjoint = replace(
            base,
            options=(noun, verb),
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    _state_entry(
                        verb.note_key,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
                unsplit_cards=(
                    _state_entry(
                        noun_base,
                        SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                ),
            ),
        )

        self.assertEqual(selective_manual_split_options(disjoint), (verb,))
        self.assertEqual(
            selective_manual_split_blocked_options(disjoint),
            (noun,),
        )
        self.assertEqual(
            selective_manual_split_block_reason(disjoint, noun),
            "Existing · Unsuspended unsplit Noun family at hu2 po1; "
            "use /edit to split it",
        )
        self.assertEqual(
            selective_manual_split_block_reason(disjoint, verb),
            "",
        )
        self.assertFalse(selective_has_existing_family_conflict(disjoint))
        self.assertTrue(selective_manual_split_available(disjoint))

        same_family = replace(
            disjoint,
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    _state_entry(
                        noun.note_key,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
                unsplit_cards=disjoint.card_state_snapshot.unsplit_cards,
            ),
        )

        self.assertTrue(selective_has_existing_family_conflict(same_family))
        self.assertFalse(selective_manual_split_available(same_family))

    def test_formats_bounded_sense_and_example_options(self) -> None:
        option = _preview().options[0]
        example = SelectiveExampleCandidate(
            option_id="candidate",
            text="x" * 120,
            translation="translation",
            source_label="Corpus",
            source_filter="general",
            example_source="corpus",
            example_flag="",
        )

        self.assertEqual(sense_option_status(option), "New")
        self.assertEqual(
            sense_option_label(option),
            "New · Noun 1 · definition 1",
        )
        self.assertEqual(sense_option_description(option), "definition 1")
        self.assertLessEqual(len(example_option_label(example)), 100)
        self.assertEqual(
            example_option_description(example),
            "translation | Source: Corpus",
        )
        self.assertEqual(truncate("abcdef", 5), "ab...")

    def test_sense_options_normalize_whitespace_and_handle_empty_definitions(
        self,
    ) -> None:
        option = replace(
            _preview().options[0],
            pos_label="  Verb\n phrase  ",
            definition="  to be\n\t in   motion  ",
        )

        self.assertEqual(
            sense_option_label(option),
            "New · Verb phrase 1 · to be in motion",
        )
        self.assertEqual(sense_option_description(option), "to be in motion")

        empty = replace(option, pos_label=" \n ", definition=" \t ")
        self.assertEqual(
            sense_option_label(empty),
            "New · POS 1 · No definition available",
        )
        self.assertEqual(
            sense_option_description(empty),
            "No definition available",
        )

    def test_sense_options_and_selected_summary_stay_within_discord_limits(
        self,
    ) -> None:
        base = _preview().options[0]
        long_option = replace(base, definition="long definition " * 20)

        self.assertEqual(len(sense_option_label(long_option)), 100)
        self.assertTrue(sense_option_label(long_option).endswith("..."))
        self.assertEqual(len(sense_option_description(long_option)), 100)
        self.assertTrue(sense_option_description(long_option).endswith("..."))

        options = tuple(
            replace(
                base,
                option_id=f"sense-{index}",
                sense_index=index,
                definition=f"definition {index} " + ("detail " * 30),
            )
            for index in range(1, 11)
        )
        preview = replace(_preview(), options=options)
        summary = selected_senses_summary(
            preview,
            tuple(option.option_id for option in reversed(options)),
        )
        lines = summary.splitlines()

        self.assertEqual(len(lines), 9)
        self.assertTrue(lines[0].startswith("Noun sense 1: definition 1"))
        self.assertTrue(lines[7].startswith("Noun sense 8: definition 8"))
        self.assertEqual(lines[8], "… and 2 more")
        self.assertLessEqual(len(summary), 1024)


def _state_entry(
    note_key: str,
    state: SelectiveCardState,
    *,
    is_target: bool = True,
) -> SelectiveCardStateEntry:
    return SelectiveCardStateEntry(
        note_key=note_key,
        label=note_key.title(),
        card_state=state,
        is_target=is_target,
    )


if __name__ == "__main__":
    unittest.main()
