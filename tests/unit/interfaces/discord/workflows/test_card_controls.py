"""All cards remain reviewable, and only final confirmation delegates a write."""

import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.example_translations import (
    ExampleTranslationCache,
)
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from anki_builder_app.interfaces.discord.workflows.card_controls import (
    CardSaveReview,
    split_save_review,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.examples import (
    ExampleSelectionView,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from tests.helpers.selective_add_views import (
    OPTION_ID,
    SelectiveViewContainer,
    selective_context,
    selective_preview,
    store_selection,
)


class CardReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_paging_keeps_every_card_accessible_within_discord_limits(self):
        preview = replace(
            selective_preview(),
            language_pack_id="chinese",
            example_difficulty="beginner",
        )
        options = tuple(
            replace(
                preview.options[0],
                option_id=f"sense-{i}",
                note_key=f"note-{i}",
                definition="Meaning " * 200,
                sense_index=i + 1,
            )
            for i in range(27)
        )
        selection = SelectiveSenseSelection(
            replace(preview, options=options),
            selected_option_ids=tuple(o.option_id for o in options),
        )
        for index in range(27):
            selection = selection.with_custom_example(f"這是例句{index}。" * 100)
        cache = ExampleTranslationCache()
        cache.english.update(
            {
                c.text: "Translated English " * 100
                for c in selection.selected_examples.values()
            }
        )
        def render(page):
            return split_save_review(
                selection, ChineseDisplayFormatter("simplified", "zh"), cache, page
            )
        view = CardSaveReview(
            check=AsyncMock(return_value=True),
            save=AsyncMock(),
            back=AsyncMock(),
            cancel=AsyncMock(),
            count=27,
            render=render,
        )
        names = [f.name for f in render(0).embeds[0].fields]
        for _ in range(5):
            interaction = FakeDiscordInteraction()
            await view.next.callback(interaction)
            embeds = interaction.response.edits[-1]["embeds"]
            self.assertLessEqual(sum(len(embed) for embed in embeds), 6000)
            self.assertLessEqual(len(embeds[0].fields), 5)
            self.assertIn("这是例句", embeds[0].fields[0].value)
            self.assertIn("Translated English", embeds[0].fields[0].value)
            names.extend(f.name for f in embeds[0].fields)
        self.assertEqual(
            [name.split(" · ")[0] for name in names],
            [f"Card {i}" for i in range(1, 28)],
        )
        self.assertTrue(view.next.disabled)
        view.save_callback.assert_not_awaited()

    async def test_split_review_requires_green_save_and_rejects_retired_review(self):
        sessions, sid = store_selection(
            selective_preview(), selected_option_ids=(OPTION_ID,)
        )
        sessions.update(
            sid, lambda selection: selection.with_custom_example("Chosen sentence.")
        )
        container = SelectiveViewContainer()
        owner = ExampleSelectionView(
            sid, sessions=sessions, container=container, context=selective_context()
        )
        owner.save_selection = AsyncMock()
        interaction = FakeDiscordInteraction()
        await owner.finalize.callback(interaction)
        review = interaction.response.edits[-1]["view"]
        owner.save_selection.assert_not_awaited()
        intruder = FakeDiscordInteraction(user_id=999)
        await review.save.callback(intruder)
        self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
        owner.save_selection.assert_not_awaited()
        await review.back.callback(FakeDiscordInteraction())
        stale = FakeDiscordInteraction()
        await review.save.callback(stale)
        self.assertTrue(stale.response.sent_messages[-1]["ephemeral"])
        owner.save_selection.assert_not_awaited()

        fresh_owner = ExampleSelectionView(
            sid, sessions=sessions, container=container, context=selective_context()
        )
        fresh_owner.save_selection = AsyncMock()
        fresh = FakeDiscordInteraction()
        await fresh_owner.finalize.callback(fresh)
        current_review = fresh.response.edits[-1]["view"]
        await current_review.save.callback(FakeDiscordInteraction())
        fresh_owner.save_selection.assert_awaited_once()
        await container.preview_tasks.aclose()
        await container.translations.aclose()
