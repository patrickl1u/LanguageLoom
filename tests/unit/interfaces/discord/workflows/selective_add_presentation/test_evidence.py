"""Tests for selective-add source evidence formatting."""

from __future__ import annotations

from dataclasses import replace
import unittest

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.evidence import (
    safe_source_url,
    selective_card_state_fields,
    sense_preview_fields,
    source_markdown_link,
    source_provider_label,
)
from .test_preview import _preview


class SelectiveAddEvidenceTests(unittest.TestCase):
    def test_accepts_safe_sources_and_rejects_credentials(self) -> None:
        source = "https://jisho.org/search/water"

        self.assertEqual(safe_source_url(source), source)
        self.assertEqual(source_provider_label(source), "Jisho (JMdict)")
        self.assertEqual(
            safe_source_url("https://user:secret@example.com/source"),
            "",
        )
        self.assertEqual(
            source_markdown_link(
                source,
                provider="Jisho (JMdict)",
                term="water",
            ),
            "[Jisho (JMdict) \u2014 water]"
            "(https://jisho.org/search/water)",
        )

    def test_exact_card_states_use_stable_headings_order_and_labels(
        self,
    ) -> None:
        base = _preview(source_urls=("", ""))
        preview = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    _state_entry(
                        "split-new",
                        "Noun sense 1",
                        SelectiveCardState.NEW,
                        option_id=base.options[0].option_id,
                    ),
                    _state_entry(
                        "split-no-cards",
                        "Noun sense 2",
                        SelectiveCardState.EXISTING_NO_CARDS,
                        option_id=base.options[1].option_id,
                    ),
                    _state_entry(
                        "split-orphan",
                        "Noun sense 3 (orphan)",
                        SelectiveCardState.EXISTING_SUSPENDED,
                        is_target=False,
                    ),
                ),
                unsplit_cards=(
                    _state_entry(
                        "unsplit-target",
                        "Noun family",
                        SelectiveCardState.EXISTING_MIXED,
                    ),
                    _state_entry(
                        "unsplit-legacy",
                        "Legacy family",
                        SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                ),
            ),
        )

        fields = selective_card_state_fields(preview)

        self.assertEqual(
            [field.name for field in fields],
            [
                "Target Card State",
                "Existing Split Cards",
                "Existing Unsplit Cards",
            ],
        )
        self.assertEqual(
            fields[0].value.splitlines(),
            [
                "Noun sense 1: New",
                "Noun sense 2: Existing · No cards",
                "Noun family: Existing · Mixed",
                "Legacy family: Existing · Unsuspended",
            ],
        )
        self.assertEqual(
            fields[1].value.splitlines(),
            [
                "Noun sense 2: Existing · No cards",
                "Noun sense 3 (orphan): Existing · Suspended",
            ],
        )
        self.assertEqual(
            fields[2].value.splitlines(),
            [
                "Noun family: Existing · Mixed",
                "Legacy family: Existing · Unsuspended",
            ],
        )

    def test_sense_fields_keep_senses_before_existing_family_evidence(
        self,
    ) -> None:
        base = _preview(source_urls=("", ""))
        second = replace(
            base.options[1],
            card_state=SelectiveCardState.EXISTING_NO_CARDS,
        )
        preview = replace(
            base,
            options=(base.options[0], second),
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    _state_entry(
                        second.note_key,
                        "Noun sense 2",
                        SelectiveCardState.EXISTING_NO_CARDS,
                        option_id=second.option_id,
                    ),
                    _state_entry(
                        "orphan",
                        "Noun sense 3 (orphan)",
                        SelectiveCardState.EXISTING_SUSPENDED,
                        is_target=False,
                    ),
                ),
                unsplit_cards=(
                    _state_entry(
                        "new-family",
                        "Noun family",
                        SelectiveCardState.NEW,
                    ),
                    _state_entry(
                        "existing-family",
                        "Verb family",
                        SelectiveCardState.EXISTING_MIXED,
                    ),
                ),
            ),
        )

        fields = sense_preview_fields(preview)

        self.assertEqual(
            [field.name for field in fields],
            [
                "Card 1 · Noun · 1 sense · Dictionary",
                "Card 2 · Noun · 1 sense · Dictionary",
                "Direct Unsplit Targets",
                "Existing Split Cards",
            ],
        )
        self.assertEqual(
            fields[0].value.splitlines(),
            ["Sense 1: [New] definition 1"],
        )
        self.assertEqual(
            fields[1].value.splitlines(),
            ["Sense 1: [Existing · No cards] definition 2"],
        )
        self.assertNotIn(
            "Target Card State",
            {field.name for field in fields},
        )
        self.assertEqual(
            fields[2].value.splitlines(),
            [
                "Noun family: New",
                "Verb family: Existing · Mixed",
            ],
        )
        self.assertEqual(
            fields[3].value,
            "Noun sense 3 (orphan): Existing · Suspended",
        )
        self.assertNotIn(
            "Existing Unsplit Cards",
            {field.name for field in fields},
        )

    def test_blocked_sense_names_the_exact_unsplit_migration_route(self) -> None:
        base = _preview(source_urls=("",))
        option = base.options[0]
        preview = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    _state_entry(
                        option.base_note_key,
                        "Noun family · hu2 po1 · noun",
                        SelectiveCardState.EXISTING_SUSPENDED,
                        is_target=False,
                    ),
                ),
            ),
        )

        fields = sense_preview_fields(preview)
        by_name = {field.name: field.value for field in fields}

        self.assertIn("Blocked:", by_name["Senses"])
        self.assertIn("use /edit to split it", by_name["Senses"])
        self.assertIn("Noun sense 1", by_name["Blocked Split Routes"])
        self.assertIn("Existing · Suspended", by_name["Blocked Split Routes"])

    def test_direct_targets_are_chunked_without_hiding_exact_rows(self) -> None:
        base = _preview(source_urls=("",))
        targets = tuple(
            _state_entry(
                f"target-{index}",
                f"Noun family {index} " + ("x" * 120),
                SelectiveCardState.NEW,
            )
            for index in range(12)
        )
        preview = replace(
            base,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=targets,
            ),
        )

        fields = sense_preview_fields(preview)
        target_fields = [
            field
            for field in fields
            if field.name.startswith("Direct Unsplit Targets")
        ]
        rendered = "\n".join(field.value for field in target_fields)

        self.assertGreater(len(target_fields), 1)
        for index in range(12):
            self.assertIn(f"Noun family {index} ", rendered)
        self.assertNotIn("… and", rendered)


def _state_entry(
    note_key: str,
    label: str,
    state: SelectiveCardState,
    *,
    option_id: str = "",
    is_target: bool = True,
) -> SelectiveCardStateEntry:
    return SelectiveCardStateEntry(
        note_key=note_key,
        label=label,
        card_state=state,
        option_id=option_id,
        is_target=is_target,
    )


if __name__ == "__main__":
    unittest.main()
