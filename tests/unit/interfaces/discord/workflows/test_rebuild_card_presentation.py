"""Tests for rebuild Discord presentation projections."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveSenseOption,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_card_presentation import (
    rebuild_preview_files,
    rebuild_preview_lines,
    rebuild_split_prompt_payload,
    should_prompt_rebuild_split,
)


class RebuildCardPresentationTests(unittest.TestCase):
    def test_split_prompt_requires_multiple_enabled_unsplit_senses(self) -> None:
        unsplit = _state(note_key="key")
        strict = _state(
            note_key="trad\u241fsimp\u241fverb\u241freading\u241fs1",
        )
        preview = _selective_preview(
            options=(_sense_option(1), _sense_option(2))
        )

        self.assertTrue(
            should_prompt_rebuild_split(
                unsplit,
                preview,
            )
        )
        self.assertFalse(
            should_prompt_rebuild_split(
                strict,
                preview,
            )
        )
        self.assertFalse(
            should_prompt_rebuild_split(
                unsplit,
                replace(preview, disabled_reason="disabled"),
            )
        )
        self.assertFalse(
            should_prompt_rebuild_split(
                unsplit,
                replace(preview, options=preview.options[:1]),
            )
        )

    def test_split_prompt_renders_schedule_facts(self) -> None:
        cases = (
            (
                CardScheduleSummary(note_id=1, card_ids=(), studied=False),
                "No Anki cards found for the current note.",
            ),
            (
                CardScheduleSummary(note_id=1, card_ids=(10,), studied=False),
                "The current card has no review history yet.",
            ),
            (
                CardScheduleSummary(
                    note_id=1,
                    card_ids=(10, 11),
                    studied=True,
                    total_reps=8,
                    max_interval=21,
                ),
                "Preserve schedule from 2 cards: 8 review(s), max interval 21 day(s).",
            ),
        )

        for summary, expected in cases:
            with self.subTest(expected=expected):
                payload = rebuild_split_prompt_payload(
                    "test",
                    _selective_preview(),
                    summary,
                )
                schedule_field = next(
                    field
                    for field in payload.embeds[0].fields
                    if field.name == "Schedule"
                )
                self.assertEqual(schedule_field.value, expected)

    def test_split_prompt_shows_existing_unsplit_source_state_once(self) -> None:
        options = tuple(_sense_option(index) for index in (1, 2))
        preview = _selective_preview(
            options=options,
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="base-key",
                        label="Verb family",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )

        payload = rebuild_split_prompt_payload(
            "test",
            preview,
            CardScheduleSummary(note_id=1, card_ids=(10,), studied=True),
        )

        source_fields = [
            field
            for field in payload.embeds[0].fields
            if field.name == "Existing Unsplit Cards"
        ]
        self.assertEqual(len(source_fields), 1)
        self.assertEqual(
            source_fields[0].value,
            "Verb family: Existing · Suspended",
        )

    def test_split_prompt_orders_senses_orphans_source_and_schedule(self) -> None:
        options = (
            _sense_option(1),
            _sense_option(
                2,
                card_state=SelectiveCardState.EXISTING_NO_CARDS,
            ),
        )
        preview = _selective_preview(
            options=options,
            snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    SelectiveCardStateEntry(
                        note_key=options[0].note_key,
                        label="Verb sense 1",
                        card_state=SelectiveCardState.NEW,
                        option_id=options[0].option_id,
                    ),
                    SelectiveCardStateEntry(
                        note_key=options[1].note_key,
                        label="Verb sense 2",
                        card_state=SelectiveCardState.EXISTING_NO_CARDS,
                        option_id=options[1].option_id,
                    ),
                    SelectiveCardStateEntry(
                        note_key="base-key\u241fs3",
                        label="Verb sense 3 (orphan)",
                        card_state=SelectiveCardState.EXISTING_MIXED,
                        is_target=False,
                        blocks_direct_write=True,
                    ),
                ),
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="base-key",
                        label="Verb family",
                        card_state=SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )

        payload = rebuild_split_prompt_payload(
            "test",
            preview,
            CardScheduleSummary(
                note_id=1,
                card_ids=(10, 11),
                studied=True,
                total_reps=8,
                max_interval=21,
            ),
        )
        fields = payload.embeds[0].fields

        self.assertEqual(
            [field.name for field in fields],
            [
                "Senses",
                "Schedule",
                "Existing Split Cards",
                "Existing Unsplit Cards",
            ],
        )
        self.assertEqual(
            fields[0].value.splitlines(),
            [
                "Verb sense 1: [New] definition 1",
                "Verb sense 2: [Existing · No cards] definition 2",
            ],
        )
        self.assertEqual(
            fields[2].value.splitlines(),
            [
                "Verb sense 2: Existing · No cards",
                "Verb sense 3 (orphan): Existing · Mixed",
            ],
        )
        self.assertEqual(
            fields[3].value,
            "Verb family: Existing · Suspended",
        )
        self.assertEqual(
            fields[1].value,
            "Preserve schedule from 2 cards: 8 review(s), "
            "max interval 21 day(s).",
        )
        self.assertNotIn(
            "Target Card State",
            {field.name for field in fields},
        )

    def test_preview_lines_and_files_reflect_generated_media(self) -> None:
        state = _state(note_key="key")
        new_fields = {
            **state.fields,
            "Pinyin": "new-pin",
            "Definition": "new definition",
            "AltForms": "variant",
        }
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            word = root / "word.mp3"
            sentence = root / "sentence.mp3"
            word.write_text("word", encoding="utf-8")
            sentence.write_text("sentence", encoding="utf-8")
            preview = RebuildPreview(
                field_updates=tuple(new_fields.items()),
                word_audio_path=word,
                sentence_audio_path=sentence,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )

            lines = rebuild_preview_lines(
                "trad",
                state,
                preview,
                ChineseVocabTemplate(),
            )
            files = rebuild_preview_files(preview)
            try:
                self.assertIn("**Preview for trad** (Verb)", lines)
                self.assertIn("Pinyin: `reading` \u2192 `new-pin`", lines)
                self.assertEqual(
                    [file.filename for file in files],
                    ["word_word.mp3", "sentence_sentence.mp3"],
                )
            finally:
                for file in files:
                    file.close()

        empty = RebuildPreview(
            field_updates=(),
            word_audio_path=None,
            sentence_audio_path=None,
            original_word_audio_field="",
            original_sentence_audio_field="",
            alt_form_patches=(),
        )
        self.assertEqual(rebuild_preview_files(empty), [])


def _sense_option(
    index: int,
    *,
    card_state: SelectiveCardState = SelectiveCardState.NEW,
) -> SelectiveSenseOption:
    return SelectiveSenseOption(
        option_id=f"b0:s{index}",
        bundle_index=0,
        sense_index=index,
        pos_key="verb",
        pos_label="Verb",
        definition=f"definition {index}",
        definition_source="dictionary",
        pronunciation="reading",
        pronunciation_options=(),
        base_note_key="base-key",
        note_key=f"base-key\u241fs{index}",
        card_state=card_state,
    )


def _selective_preview(
    *,
    options: tuple[SelectiveSenseOption, ...] = (),
    snapshot: SelectiveCardStateSnapshot | None = None,
) -> SelectiveAddPreview:
    return SelectiveAddPreview(
        raw_term="test",
        term="test",
        primary="test",
        secondary="",
        matched_term="test",
        entries=(),
        seed_definitions=(),
        seed_pronunciation="reading",
        bundles=(),
        alt_forms=(),
        usage_notes="",
        options=options,
        card_state_snapshot=snapshot or SelectiveCardStateSnapshot(),
    )


def _state(*, note_key: str) -> NoteEditState:
    template = ChineseVocabTemplate()
    return NoteEditState(
        note_id=1,
        note_key=note_key,
        revision="test-revision",
        fields={
            "NoteKey": note_key,
            "Traditional": "trad",
            "Simplified": "simp",
            "POS": "Verb",
            "Pinyin": "reading",
            "Definition": "old definition",
            "AltForms": "",
        },
        template_id=template.template_id,
    )


if __name__ == "__main__":
    unittest.main()
