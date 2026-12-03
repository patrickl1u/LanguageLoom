"""Save consequences and complete display text for whole-card review."""

import unittest
from dataclasses import replace

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState as State,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveCardStatus,
    custom_selective_example_candidate,
)
from anki_builder_app.deck_content.workflows.unsplit_examples import (
    UnsplitExampleSelection,
    unsplit_example_targets,
)
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    fit_discord_payload,
    payload_embed_char_count,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.unsplit_review import (
    full_text_payload,
    review_payload,
    target_state,
)
from tests.helpers.selective_add_views import selective_preview


def fixture(count=7):
    original = selective_preview()
    preview = replace(
        original,
        primary="學習",
        secondary="学习",
        language_pack_id="chinese",
        example_difficulty="beginner",
        bundles=original.bundles * count,
        unsplit_target_identities=tuple(
            (i, f"target-{i}", "Verb") for i in range(count)
        ),
    )
    candidate = replace(
        custom_selective_example_candidate("first", "我每天學習中文。"),
        translation="I study Chinese every day.",
        source_label="corpus",
    )
    draft = UnsplitExampleSelection(
        unsplit_example_targets(preview),
        tuple((f"target-{i}", (candidate,)) for i in range(count)),
    ).with_ranked_defaults()
    return preview, draft


class ReviewPresentationTests(unittest.TestCase):
    def test_save_summary_counts_all_pages_and_matches_states_by_bound_identity(self):
        preview, draft = fixture()
        states = (
            State.NEW,
            State.EXISTING_UNSUSPENDED,
            State.EXISTING_SUSPENDED,
            State.EXISTING_MIXED,
            State.EXISTING_NO_CARDS,
            State.NEW,
            State.UNKNOWN,
        )
        entries = tuple(
            SelectiveCardStateEntry(
                "legacy" if i == 2 else f"target-{i}", "label", state
            )
            for i, state in enumerate(states)
        )
        preview = replace(
            preview,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=tuple(reversed(entries)),
                family_bindings=(("target-2", "legacy"),),
            ),
        )
        payload = review_payload(
            preview,
            draft,
            ExampleTranslationCache(),
            ChineseDisplayFormatter("both", "zh"),
            {},
            page=0,
            selected_index=2,
        )
        fields = payload.embeds[0].fields
        self.assertIn("Card 1 · Verb · Add", fields[0].name)
        self.assertIn("Update", fields[2].name)
        self.assertIn("Suspended", fields[2].value)
        self.assertIn("Mixed", fields[3].value)
        self.assertIn("Recreate missing cards", fields[4].name)
        self.assertEqual(
            fields[-1].value,
            "Add: 2; Update: 3; Recreate missing cards: 1; Not checked: 1. Save checks Anki again before writing.",
        )
        self.assertNotIn("Choose how", payload.embeds[0].description)
        for status in (SelectiveCardStatus.PENDING, SelectiveCardStatus.UNAVAILABLE):
            changed = replace(
                preview,
                card_state_snapshot=replace(preview.card_state_snapshot, status=status),
            )
            payload = review_payload(
                changed,
                draft,
                ExampleTranslationCache(),
                ChineseDisplayFormatter("both", "zh"),
                {},
                page=1,
                selected_index=5,
            )
            self.assertIn("Not checked: 7", payload.embeds[0].fields[-1].value)
        self.assertIs(target_state(preview, "missing"), State.UNKNOWN)

    def test_format_before_visible_clipping_and_full_text_preserves_complete_content(
        self,
    ):
        preview, draft = fixture(1)
        original = dict(draft.chosen)["target-0"]
        sentence = "我每天學習中文。" * 90
        candidate = replace(original, text=sentence, translation="English " * 150)
        draft = replace(draft, chosen=(("target-0", candidate),))
        cache = ExampleTranslationCache()
        for mode, expected in (
            ("both", "學習"),
            ("simplified", "学习"),
            ("traditional", "學習"),
        ):
            with self.subTest(mode=mode):
                display = ChineseDisplayFormatter(mode, "zh")
                payload = review_payload(
                    preview, draft, cache, display, {}, page=0, selected_index=0
                )
                self.assertIn(expected, payload.embeds[0].fields[0].value)
                self.assertIn("…", payload.embeds[0].fields[0].value)
                full, attachment = full_text_payload(preview, draft, 0, cache, display)
                self.assertIsNone(attachment)
                self.assertIn(display.text(sentence), full.embeds[0].description)
                self.assertIn(candidate.translation, full.embeds[0].description)
                self.assertEqual(fit_discord_payload(full), full)
        self.assertEqual(candidate.text, sentence)
        self.assertEqual(cache.english, {})
        huge = replace(candidate, text=sentence * 10)
        draft = replace(draft, chosen=(("target-0", huge),))
        full, attachment = full_text_payload(
            preview, draft, 0, cache, ChineseDisplayFormatter("both", "zh")
        )
        self.assertIn(huge.text, attachment)
        self.assertIn("attached", full.content)

    def test_pending_english_fallback_and_worst_case_overview_stay_bounded(self):
        preview, draft = fixture(5)
        candidate = replace(
            dict(draft.chosen)["target-0"], text="學習" * 500, translation=""
        )
        draft = replace(
            draft,
            chosen=tuple((f"target-{i}", candidate) for i in range(5)),
            targets=tuple(
                replace(t, definitions=("Definition " * 100,)) for t in draft.targets
            ),
        )
        display = ChineseDisplayFormatter("simplified", "zh")
        cache = ExampleTranslationCache()
        full, _ = full_text_payload(preview, draft, 0, cache, display)
        self.assertIn("Translating English", full.embeds[0].description)
        cache.english[candidate.text] = "English " * 150
        payload = review_payload(
            preview, draft, cache, display, {}, page=0, selected_index=0
        )
        self.assertEqual(fit_discord_payload(payload), payload)
        self.assertLessEqual(payload_embed_char_count(payload), 5000)
        cache.english[candidate.text] = ""
        full, _ = full_text_payload(preview, draft, 0, cache, display)
        self.assertIn("English translation unavailable", full.embeds[0].description)
