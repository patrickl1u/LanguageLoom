
"""Inline sound suggestions with real dictionaries, sessions and delivery adapters."""
from tests.helpers.discord_display import DisplayRequest, ChineseDisplayFormatter

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import discord

from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundIndex,
    MandarinSoundSearch,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveSenseSelection,
    SelectiveCardStatus,
)
from anki_builder_app.interfaces.discord.presentation import (
    send_discord_payload,
    edit_discord_payload,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.sound_suggestions import (
    needs_sound_suggestions,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_preview_payload,
)
from tests.fixtures.mandarin_sounds import DictionaryHttp, Frequencies, entry
from tests.helpers.selective_add_views import (
    FakeInteraction,
    SelectiveViewContainer,
    buttons_by_label,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)

MODULE = "anki_builder_app.interfaces.discord.workflows.selective_add.sound_suggestions"


class PublicContentContainer(SelectiveViewContainer):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self.calls = []

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is MandarinSoundSearch:
            self.calls.append(dependency)
            return self.service
        return super().get(dependency)

    def __call__(self, context):
        return DisplayRequest()


class Message:
    def __init__(self):
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self


class SoundSuggestionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "cedict.u8"
        path.write_text(
            "粥 粥 [zhou1] /congee/\n奏 奏 [zou4] /play/\n周 周 [zhou1] /week/\n"
            "羽 羽 [yu3] /feather/\n玉 玉 [yu4] /jade/\n",
            encoding="utf-8",
        )
        service = MandarinSoundSearch(
            MandarinSoundIndex(CedictSource(path)),
            Frequencies({"粥": 100}),
            DictionaryHttp().source(),
        )
        self.container = PublicContentContainer(service)
        self.original = replace(
            selective_preview(),
            term="揍",
            raw_term="揍",
            primary="揍",
            secondary="揍",
            language_pack_id="chinese",
            bundles=(),
            options=(),
            seed_definitions=(),
            seed_pronunciation="zòu",
            entries=(entry("揍", "zòu", homophones=("奏",)),),
        )
        self.sessions, self.session_id = store_selection(self.original)
        self.view = self.new_view()
        self.message = Message()
        self.addCleanup(patch.stopall)
        patch(f"{MODULE}.asyncio.to_thread", immediate_to_thread).start()

    async def test_missing_word_citation_inference_reaches_inline_dropdown(self):
        path = self.container.service.index.source.path
        path.write_text(
            "稀飯 稀饭 [xi1 fan4] /porridge/\n聲音 声音 [sheng1 yin1] /sound/\n",
            encoding="utf-8",
        )
        for term, expected in (("稀反", "稀飯"), ("升音", "聲音")):
            preview = replace(
                self.original,
                term=term,
                primary=term,
                raw_term=term,
                entries=(),
                seed_pronunciation="",
            )
            self.sessions.update(
                self.session_id, lambda s, preview=preview: s.with_preview(preview)
            )
            view = self.new_view()
            sounds = await self.deliver(view)
            self.assertEqual(sounds.result.suggestions[0].word.traditional, expected)
            self.assertEqual(sounds.result.query.source, "Inferred citation reading")
            self.assertTrue(sounds.menu.options[0].label.startswith(expected))

    async def test_status_and_sound_edits_serialize_without_losing_suggestions(self):
        sounds = await self.deliver()
        entered, release = asyncio.Event(), asyncio.Event()
        active = 0
        maximum = 0
        edits = []

        async def gated_edit(**kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            entered.set()
            try:
                await release.wait()
                edits.append(kwargs)
                return self.message
            finally:
                active -= 1

        self.view.card_status.edit = gated_edit
        _, revision = self.sessions.begin_card_state_read(self.session_id, expected_selection_revision=0)
        ready = replace(self.original, card_state_snapshot=replace(
            self.original.card_state_snapshot, status=SelectiveCardStatus.UNAVAILABLE,
        ))
        status_task = asyncio.create_task(self.view.card_status.publish(ready, revision))
        await asyncio.wait_for(entered.wait(), timeout=1)
        sound_task = asyncio.create_task(sounds.publish(
            gated_edit, selective_preview_payload(self.original), sounds.result,
        ))
        release.set()
        await asyncio.wait_for(asyncio.gather(status_task, sound_task), timeout=1)
        self.assertEqual(maximum, 1)
        replacement = edits[-1]["view"]
        self.addCleanup(replacement.stop)
        self.assertIs(replacement.sound_suggestions, sounds)
        self.assertIs(sounds.view, replacement)
        self.assertIn(sounds.menu, replacement.children)
        fields = {field.name: field.value for field in edits[-1]["embeds"][0].fields}
        self.assertIn("Did you mean?", fields)
        self.assertIn("unavailable", fields["Card Status"].casefold())
        self.assertIn("Retry Card Status", buttons_by_label(replacement))
        self.assertEqual(self.sessions.get(self.session_id).selection_revision, 0)

    def new_view(self):
        view = SelectiveAddPreviewView(
            self.session_id,
            sessions=self.sessions,
            container=self.container,
            context=selective_context(),
        )
        self.addCleanup(view.stop)
        return view

    async def deliver(self, view=None):
        view = view or self.view

        async def send(*args, **kwargs):
            return self.message

        await send_discord_payload(
            send,
            selective_preview_payload(
                self.sessions.get(self.session_id).selection.preview
            ),
            view=view,
        )
        self.assertIsNotNone(view.sound_suggestions.task)
        await view.sound_suggestions.task
        return view.sound_suggestions

    def select_congee(self, sounds):
        identity = next(
            identity
            for identity, c in sounds.published.items()
            if c.word.traditional == "粥"
        )
        sounds.menu._values = [identity]

    async def test_automatic_delivery_renders_both_sources_without_anki_or_save(self):
        before = self.sessions.get(self.session_id)
        sounds = await self.deliver()
        self.assertNotIn("Similar sounds", buttons_by_label(self.view))
        self.assertTrue(self.view.add_unsplit.disabled)
        self.assertFalse(self.view.lookup_definition.disabled)
        self.assertFalse(self.view.custom_definition.disabled)
        self.assertEqual(len(sounds.menu.options), 3)
        self.assertIn("congee", " ".join(o.description for o in sounds.menu.options))
        fields = self.message.edits[-1]["embeds"][0].fields
        self.assertTrue(any(f.name == "Did you mean?" for f in fields))
        self.assertTrue(any("Same pronunciation" in f.value for f in fields))
        self.assertTrue(any("z → zh" in f.value and "4 → 1" in f.value for f in fields))
        after = self.sessions.get(self.session_id)
        self.assertIs(after.selection, before.selection)
        self.assertEqual(after.selection_revision, before.selection_revision)
        self.assertEqual(self.container.calls, [MandarinSoundSearch])
        # Editing the same delivered view does not restart the task.
        await edit_discord_payload(
            self.message.edit, selective_preview_payload(self.original), view=self.view
        )
        self.assertEqual(self.container.calls, [MandarinSoundSearch])

    async def test_missing_yu_does_not_offer_zhou_even_with_bad_link_and_frequency(
        self,
    ):
        for pinyin in ("yǔ", "yù"):
            preview = replace(
                self.original,
                term="與",
                raw_term="與",
                primary="與",
                seed_pronunciation=pinyin,
                entries=(entry("與", pinyin, homophones=("周",)),),
            )
            self.sessions.update(
                self.session_id, lambda s, preview=preview: s.with_preview(preview)
            )
            view = self.new_view()
            sounds = await self.deliver(view)
            self.assertTrue(sounds.result.suggestions)
            self.assertFalse(any("zhōu" in o.label for o in sounds.menu.options))
            self.assertTrue(
                all(c.word.traditional != "粥" for c in sounds.result.candidates)
            )

    async def test_defined_custom_generated_disabled_and_japanese_previews_do_not_search(
        self,
    ):
        for changes in (
            {"seed_definitions": ("a definition",)},
            {"definition_override": DefinitionOverride("custom")},
            {
                "definition_lookup": DefinitionLookupResult(
                    "ok", decision="review", definition_en="generated"
                )
            },
            {"disabled_reason": "unavailable"},
            {"language_pack_id": "japanese"},
        ):
            with self.subTest(changes=changes):
                preview = replace(self.original, **changes)
                self.assertFalse(needs_sound_suggestions(preview))
                self.sessions.update(
                    self.session_id, lambda s, preview=preview: s.with_preview(preview)
                )
                view = self.new_view()
                self.assertIsNone(view.sound_suggestions)
                await edit_discord_payload(
                    self.message.edit, selective_preview_payload(preview), view=view
                )
        self.assertFalse(self.container.calls)

    async def test_failed_lookup_still_offers_suggestions_after_preview_refresh(self):
        preview = replace(
            self.original,
            definition_lookup=DefinitionLookupResult(
                "failed", error="provider unavailable"
            ),
        )
        self.assertFalse(preview.needs_definition_lookup)
        self.assertTrue(needs_sound_suggestions(preview))
        self.sessions.update(self.session_id, lambda s: s.with_preview(preview))
        view = self.new_view()
        await edit_discord_payload(
            self.message.edit, selective_preview_payload(preview), view=view
        )
        await view.sound_suggestions.task
        self.assertIsNotNone(view.sound_suggestions.menu)
        self.assertFalse(view.custom_definition.disabled)
        self.assertFalse(view.lookup_definition.disabled)

    async def test_selection_opens_normal_preview_once_without_saving(self):
        sounds = await self.deliver()
        self.select_congee(sounds)
        replacement = replace(
            self.original,
            term="粥",
            seed_pronunciation="zhōu",
            seed_definitions=("congee",),
        )

        def prepare(container, context, original, word):
            self.assertTrue(self.sessions.get(self.session_id).refreshing)
            self.assertEqual(context.profile_id, self.original.profile_id)
            self.assertIs(original, self.original)
            self.assertEqual(word.pinyin, "zhōu")
            return SelectiveSenseSelection(replacement)

        with patch(
            f"{MODULE}.prepare_sound_word_for_request", side_effect=prepare
        ) as boundary:
            interaction = FakeInteraction()
            await sounds.menu.callback(interaction)
            self.assertIs(
                self.sessions.get(self.session_id).selection.preview, replacement
            )
            self.assertFalse(self.sessions.get(self.session_id).refreshing)
            new_view = interaction.message.edits[-1]["view"]
            self.assertIsInstance(new_view, SelectiveAddPreviewView)
            self.assertIsNone(new_view.sound_suggestions)
            await sounds.menu.callback(FakeInteraction())
            self.assertEqual(boundary.call_count, 1)
            new_view.stop()

    async def test_cross_user_busy_expired_and_stale_callbacks_cannot_replace(self):
        sounds = await self.deliver()
        self.select_congee(sounds)
        with patch(f"{MODULE}.prepare_sound_word_for_request") as prepare:
            other = FakeInteraction()
            other.user.id = 999
            await sounds.menu.callback(other)
            self.assertIn("Not your", other.response.messages[-1]["content"])
            _, revision = self.sessions.begin_selection_refresh(
                self.session_id,
                expected_selection_revision=sounds.source_revision,
                expected_review_revision=sounds.review_revision,
            )
            busy = FakeInteraction()
            await sounds.menu.callback(busy)
            self.assertIn("busy", busy.response.messages[-1]["content"])
            self.sessions.cancel_selection_refresh(
                self.session_id, claimed_revision=revision
            )
            stale = FakeInteraction()
            await sounds.menu.callback(stale)
            self.assertIn("changed", stale.response.messages[-1]["content"])
            self.sessions.discard(self.session_id)
            expired = FakeInteraction()
            await sounds.menu.callback(expired)
            self.assertIn("expired", expired.response.messages[-1]["content"])
            prepare.assert_not_called()

    async def test_late_search_cannot_replace_a_new_definition(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def blocked(function, *args, **kwargs):
            result = function(*args, **kwargs)
            started.set()
            await finish.wait()
            return result

        with patch(f"{MODULE}.asyncio.to_thread", blocked):
            self.view.after_delivery(
                self.message.edit, selective_preview_payload(self.original)
            )
            await started.wait()
            self.sessions.update(
                self.session_id,
                lambda s: s.with_preview(
                    replace(
                        self.original, definition_override=DefinitionOverride("custom")
                    )
                ),
            )
            finish.set()
            await self.view.sound_suggestions.task
        self.assertFalse(self.message.edits)
        self.assertIsNone(self.view.sound_suggestions.menu)

    async def test_two_users_share_public_index_without_crossing_sessions_or_profiles(
        self,
    ):
        other_preview = replace(
            self.original,
            term="與",
            raw_term="與",
            primary="與",
            profile_id="other-profile",
            seed_pronunciation="yǔ",
            entries=(entry("與", "yǔ"),),
        )
        other_id = self.sessions.create(
            SelectiveSenseSelection(other_preview), user_id=321, guild_id=456
        )
        other_view = SelectiveAddPreviewView(
            other_id,
            sessions=self.sessions,
            container=self.container,
            context=replace(
                selective_context(), user_id=321, profile_id="other-profile"
            ),
        )
        self.addCleanup(other_view.stop)
        other_message = Message()
        started, finish = asyncio.Event(), asyncio.Event()
        calls = 0

        async def blocked(function, *args, **kwargs):
            nonlocal calls
            result = function(*args, **kwargs)
            calls += 1
            if calls == 2:
                started.set()
            await finish.wait()
            return result

        with patch(f"{MODULE}.asyncio.to_thread", blocked):
            self.view.after_delivery(
                self.message.edit, selective_preview_payload(self.original)
            )
            other_view.after_delivery(
                other_message.edit, selective_preview_payload(other_preview)
            )
            await started.wait()
            self.sessions.update(
                self.session_id,
                lambda s: s.with_preview(
                    replace(
                        self.original, definition_override=DefinitionOverride("custom")
                    )
                ),
            )
            finish.set()
            await asyncio.gather(
                self.view.sound_suggestions.task, other_view.sound_suggestions.task
            )
        self.assertFalse(self.message.edits)
        self.assertEqual(len(other_message.edits), 1)
        self.assertEqual(
            other_view.sound_suggestions.result.query.pronunciation.value, "yǔ"
        )
        self.assertIs(self.sessions.get(other_id).selection.preview, other_preview)
        self.assertFalse(self.sessions.get(other_id).refreshing)
        self.assertEqual(
            self.container.calls, [MandarinSoundSearch, MandarinSoundSearch]
        )

    async def test_failed_replacement_restores_and_delivery_failure_does_not_rollback_commit(
        self,
    ):
        sounds = await self.deliver()
        self.select_congee(sounds)
        with patch(
            f"{MODULE}.prepare_sound_word_for_request",
            side_effect=RuntimeError("provider down"),
        ):
            interaction = FakeInteraction()
            await sounds.menu.callback(interaction)
        self.assertIs(
            self.sessions.get(self.session_id).selection.preview, self.original
        )
        self.assertFalse(self.sessions.get(self.session_id).refreshing)
        self.assertIn("restored", interaction.followup.sent[-1]["content"])
        restored = interaction.message.edits[-1]["view"]
        sounds = await self.deliver(restored)
        self.select_congee(sounds)
        replacement = replace(self.original, term="粥", seed_definitions=("congee",))
        interaction = FakeInteraction()
        interaction.message.edit = AsyncMock(side_effect=RuntimeError("Discord down"))
        with (
            patch(
                f"{MODULE}.prepare_sound_word_for_request",
                return_value=SelectiveSenseSelection(replacement),
            ),
            self.assertRaises(RuntimeError),
        ):
            await sounds.menu.callback(interaction)
        self.assertIs(self.sessions.get(self.session_id).selection.preview, replacement)
        self.assertFalse(self.sessions.get(self.session_id).refreshing)

    async def test_search_failure_preserves_actions_and_timeout_cancels_task(self):
        with patch.object(
            self.container.service, "local", side_effect=RuntimeError("offline")
        ):
            await self.deliver()
        self.assertIn(
            "unavailable", self.message.edits[-1]["embeds"][0].fields[-1].value
        )
        self.assertFalse(self.view.lookup_definition.disabled)
        view = self.new_view()
        started, finish = asyncio.Event(), asyncio.Event()

        async def blocked(function, *args, **kwargs):
            started.set()
            await finish.wait()

        with patch(f"{MODULE}.asyncio.to_thread", blocked):
            view.after_delivery(
                self.message.edit, selective_preview_payload(self.original)
            )
            await started.wait()
            await view.on_timeout()
            with self.assertRaises(asyncio.CancelledError):
                await view.sound_suggestions.task

    async def test_four_defined_reading_selectors_fit_without_sound_button(self):
        defined = replace(selective_preview(), language_pack_id="chinese")
        defined = replace(defined, bundles=defined.bundles * 4)
        self.sessions.update(self.session_id, lambda s: s.with_preview(defined))
        view = self.new_view()
        self.assertEqual(
            len([c for c in view.children if isinstance(c, discord.ui.Select)]), 4
        )
        self.assertNotIn("Similar sounds", buttons_by_label(view))
        self.assertLessEqual(len(view.to_components()), 5)

    async def test_local_results_arrive_first_and_queued_identity_survives_reordering(
        self,
    ):
        started, finish = asyncio.Event(), asyncio.Event()

        async def blocked(function, *args, **kwargs):
            result = function(*args, **kwargs)
            if function == self.container.service.rank:
                started.set()
                await finish.wait()
            return result

        sounds = self.view.sound_suggestions
        with patch(f"{MODULE}.asyncio.to_thread", blocked):
            self.view.after_delivery(
                self.message.edit, selective_preview_payload(self.original)
            )
            await started.wait()
            self.assertEqual(len(self.message.edits), 1)
            initial_values = [o.value for o in sounds.menu.options]
            self.select_congee(sounds)
            queued_value = sounds.menu.values[0]
            finish.set()
            await sounds.task
        self.assertEqual(len(self.message.edits), 2)
        self.assertNotEqual(initial_values, [o.value for o in sounds.menu.options])
        self.assertIn(queued_value, [o.value for o in sounds.menu.options])
        self.assertEqual(
            sum(
                f.name == "Did you mean?"
                for f in self.message.edits[-1]["embeds"][0].fields
            ),
            1,
        )
        sounds.menu._values = [queued_value]
        replacement = replace(self.original, term="粥", seed_definitions=("congee",))
        with patch(
            f"{MODULE}.prepare_sound_word_for_request",
            return_value=SelectiveSenseSelection(replacement),
        ) as prepare:
            await sounds.choose(FakeInteraction())
        self.assertEqual(prepare.call_args.args[3].traditional, "粥")

    async def test_enrichment_failure_keeps_local_results_and_unknown_identity_is_rejected(
        self,
    ):
        with patch.object(
            self.container.service.frequencies,
            "frequencies",
            side_effect=RuntimeError("offline"),
        ):
            sounds = await self.deliver()
        self.assertEqual(len(self.message.edits), 2)  # local + Kaikki provenance
        self.assertTrue(sounds.menu.options)
        sounds.menu._values = ["sound:foreign-session"]
        with patch(f"{MODULE}.prepare_sound_word_for_request") as prepare:
            interaction = FakeInteraction()
            await sounds.choose(interaction)
            prepare.assert_not_called()
        self.assertIn(
            "displayed alternatives", interaction.response.messages[-1]["content"]
        )

    async def test_selection_settles_in_flight_enrichment_edit_before_replacement(self):
        started, finish, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        edits = []

        async def blocked_edit(**kwargs):
            if edits:
                started.set()
                await finish.wait()
            edits.append(kwargs)
            return self.message

        sounds = self.view.sound_suggestions
        self.view.after_delivery(blocked_edit, selective_preview_payload(self.original))
        await started.wait()
        self.select_congee(sounds)
        original_stop = sounds.stop

        def stop():
            original_stop()
            cancelled.set()

        replacement = replace(self.original, term="粥", seed_definitions=("congee",))
        with (
            patch.object(sounds, "stop", side_effect=stop),
            patch(
                f"{MODULE}.prepare_sound_word_for_request",
                return_value=SelectiveSenseSelection(replacement),
            ) as prepare,
        ):
            interaction = FakeInteraction()
            choice = asyncio.create_task(sounds.choose(interaction))
            await cancelled.wait()
            self.assertFalse(choice.done())
            prepare.assert_not_called()
            finish.set()
            await choice
        self.assertEqual(len(edits), 2)
        self.assertTrue(sounds.task.done())
        self.assertIs(self.sessions.get(self.session_id).selection.preview, replacement)

    async def test_definition_action_cancels_pending_enrichment_after_local_delivery(
        self,
    ):
        started, finish = asyncio.Event(), asyncio.Event()

        async def blocked(function, *args, **kwargs):
            if function == self.container.service.enrich_target:
                started.set()
                await finish.wait()
            return function(*args, **kwargs)

        with patch(f"{MODULE}.asyncio.to_thread", blocked):
            self.view.after_delivery(
                self.message.edit, selective_preview_payload(self.original)
            )
            await started.wait()
            self.assertTrue(await self.view.interaction_check(FakeInteraction()))
        await self.container.preview_tasks.aclose()
        self.assertTrue(self.view.sound_suggestions.task.cancelled())
        self.assertEqual(len(self.message.edits), 1)
        self.assertFalse(self.container.service.frequencies.calls)
