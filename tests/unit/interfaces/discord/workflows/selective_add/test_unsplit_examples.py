"""A multi-meaning word can choose a sentence without entering the split route."""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch, sentinel

import discord

from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.deck_content.workflows.selective_add_models import (
    custom_selective_example_candidate,
)
from anki_builder_app.interfaces.discord.workflows.bilingual_examples import (
    BilingualExampleMenu,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction, FakeDiscordMessage
from tests.helpers.example_translations import Translator, HeldExecutor, service
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    SelectiveViewContainer,
    buttons_by_label,
    select_by_type,
    selective_context,
    selective_preview,
    store_selection,
)


class DeliveredMessage(FakeDiscordMessage):
    async def edit(self, **kwargs):
        await super().edit(**kwargs)
        return self


class UnsplitJourneyTests(unittest.IsolatedAsyncioTestCase):
    async def test_learning_sentence_reaches_suggestion_dropdown_and_anki_save(self):
        from dataclasses import fields
        import html
        import re
        import time
        from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
        from anki_builder_app.content.learning_corpora.models import LearningSentence
        from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
        from anki_builder_app.content.learning_corpora.frequencies import CachedManualFrequencies, ManualFrequencyMemo
        from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
        from anki_builder_app.deck_content.workflows.reviewed_unsplit_add import ReviewedUnsplitAddWorkflow
        from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
        from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
        from anki_builder_app.interfaces.discord.workflows.selective_add.requests import fetch_examples_for_request
        from anki_builder_app.languages.chinese.script import to_simplified
        from anki_builder_app.study_profiles.models import StudyProfile
        from tests.helpers.language_packs import chinese_language_pack_with_entries
        from tests.helpers.learning_corpora import TaggedSentences, RecordingLearningEvents
        from tests.helpers.manual_examples import Corpus, lookup
        from tests.helpers.selective_add_views import FakeWritePolicy
        from tests.helpers.selective_workflows import _workflow, _ready_preview, FakeAnkiClientFactory, FakeAudioFacade

        language = chinese_language_pack_with_entries([{
            'word': '學習', 'lang_code': 'zh', 'pos': 'verb',
            'forms': [{'form': '学习', 'tags': ['Simplified-Chinese']}],
            'sounds': [{'pinyin': 'xué xí'}], 'senses': [{'glosses': ['to study; to learn']}],
        }])
        clients, audio = FakeAnkiClientFactory(), FakeAudioFacade()
        workflow = _workflow(language_pack=language, client_factory=clients, audio_facade=audio)
        card = replace(_ready_preview(workflow.preview, '學習'), example_difficulty='beginner',
                       profile_id=workflow.profile.profile_id)
        sentence = '我今天学习中文。'
        records = [LearningSentence('cft', sentence, 'I study Chinese today.', 'synthetic:1', sentence)]
        index = LearningCorpusIndex(build_index(records, purpose='bot', inputs={}), purpose='bot')
        self.addCleanup(index.close)
        pool = index.lookup(('學習',), deadline_monotonic=time.monotonic()+2, prefer_low_levels=True)
        tagged = {}
        for row in pool:
            normalized = to_simplified(row.text)
            before, _, after = normalized.partition('学习')
            tagged[normalized] = [(before, 'PN'), ('学习', 'VV'), (after, 'NN')]
        owner = lookup(Corpus(), language=language)
        owner = replace(owner, learning=LearningExampleSelection(index, TaggedSentences(tagged), owner.ranker,
                                                                 RecordingLearningEvents(),
                                                                 CachedManualFrequencies(ManualFrequencyMemo(owner.ranker.frequencies))))
        profile = replace(workflow.profile, example_difficulty='beginner')
        writer = ReviewedUnsplitAddWorkflow(**{f.name: getattr(workflow.unsplit, f.name)
                                              for f in fields(ReviewedUnsplitAddWorkflow)})
        dependencies = {ManualExampleLookup: owner, ReviewedUnsplitAddWorkflow: writer,
                        StudyProfile: profile, AnkiAccessPolicy: FakeWritePolicy(),
                        ChineseDisplayFormatter: ChineseDisplayFormatter('simplified', 'chinese')}

        class Container(SelectiveViewContainer):
            def __call__(self, context):
                return self
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return None
            def get(self, dependency):
                return dependencies[dependency] if dependency in dependencies else super().get(dependency)

        container = Container()
        container.translations = service(Translator())
        try:
            split = fetch_examples_for_request(container, selective_context(), card, (card.options[0].option_id,))
            self.assertTrue(split[card.options[0].option_id])
            self.assertTrue(all(':learning:' in row.option_id for row in split[card.options[0].option_id]))
            sessions, sid = store_selection(card)
            initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
            click = FakeDiscordInteraction()
            click.message = DeliveredMessage()
            await initial.add_unsplit.callback(click)
            review = click.message.edits[-1]['view']
            await review.review_english_task
            selected = next(iter(dict(sessions.get(sid).unsplit_examples.chosen).values()))
            self.assertIn(selected.text, [row.text for row in pool])
            self.assertIn(to_simplified(selected.text), review.current_payload().embeds[0].fields[0].value)
            self.assertFalse(clients.client.fields_by_note)
            change = FakeDiscordInteraction()
            await buttons_by_label(review)['Change example'].callback(change)
            chooser = change.response.edits[-1]['view']
            menu = select_by_type(chooser, BilingualExampleMenu)
            self.assertEqual(menu.options[0].value, selected.option_id)
            menu._values = [selected.option_id]
            preview_click = FakeDiscordInteraction()
            await menu.callback(preview_click)
            preview_fields = preview_click.response.edits[-1]['embeds'][0].fields
            self.assertEqual(next(field.value for field in preview_fields if field.name == 'Source'),
                             selected.source_label)
            use = FakeDiscordInteraction()
            await buttons_by_label(chooser)['Use this example'].callback(use)
            confirmed = use.response.edits[-1]['view']
            back = FakeDiscordInteraction()
            await confirmed.review.callback(back)
            review = back.response.edits[-1]['view']
            save = FakeDiscordInteraction()
            save.message = DeliveredMessage()
            await review.add_unsplit.callback(save)
            self.assertEqual(len(clients.client.fields_by_note), 1, save.followup.sent)
            stored = next(iter(clients.client.fields_by_note.values()))
            displayed = html.unescape(re.sub('<[^>]+>', '', stored['ExampleFrag']))
            self.assertIn(to_simplified(selected.text), to_simplified(displayed))
            self.assertEqual(html.unescape(stored['ExampleFlag']), selected.example_flag)
            self.assertTrue(any(to_simplified(selected.text) in to_simplified(call[0])
                                for call in audio.sentence_calls))
        finally:
            await container.preview_tasks.aclose()
            await container.translations.aclose()

    async def test_real_supplement_is_suggested_and_paginated_without_refetching(self):
        from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
        from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
        from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
        from anki_builder_app.interfaces.discord.workflows.selective_add.requests import fetch_examples_for_request
        from anki_builder_app.study_profiles.models import StudyProfile
        from tests.helpers.manual_examples import Corpus, candidate, lookup, preview as reported_preview
        from tests.helpers.selective_add_views import FakeWritePolicy

        for mode in ("both", "simplified", "traditional"):
            with self.subTest(mode=mode):
                card = reported_preview()
                corpus = Corpus(supplemental=tuple(candidate(f"醫生說第{i}位病人有心動過速。") for i in range(7)))
                owner = lookup(corpus)
                display = ChineseDisplayFormatter(mode, "chinese")
                profile = StudyProfile(card.profile_id, "Chinese", "primary", "Chinese", "Chinese",
                                       owner_user_id=123, language_pack_id="chinese",
                                       card_template_id=card.card_template_id, example_difficulty="beginner")
                dependencies = {ManualExampleLookup: owner, ChineseDisplayFormatter: display,
                                StudyProfile: profile, AnkiAccessPolicy: FakeWritePolicy()}
                class Request:
                    def __init__(self, dependencies):
                        self.dependencies = dependencies
                    def __enter__(self):
                        return self
                    def __exit__(self, *args):
                        return None
                    def get(self, dependency):
                        return self.dependencies[dependency]
                class Container(SelectiveViewContainer):
                    def __init__(self, dependencies):
                        super().__init__()
                        self.dependencies = dependencies
                    def __call__(self, context):
                        return Request(self.dependencies)
                container = Container(dependencies)
                translator = Translator()
                container.translations = service(translator)
                try:
                    # The sense request and whole-card route resolve the same real owner.
                    split = fetch_examples_for_request(container, selective_context(), card, (card.options[0].option_id,))
                    self.assertEqual(len(split[card.options[0].option_id]), 7)
                    corpus.queries.clear()
                    sessions, sid = store_selection(card)
                    initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
                    click = FakeDiscordInteraction()
                    click.message = DeliveredMessage()
                    await initial.add_unsplit.callback(click)
                    review = click.message.edits[-1]["view"]
                    await review.review_english_task
                    draft = sessions.get(sid).unsplit_examples
                    selected = dict(draft.chosen)["whole"]
                    self.assertIn(selected.text, [c.text for c in corpus.supplemental])
                    self.assertEqual(translator.calls[0][0], (selected.text,))
                    self.assertIn(display.text(selected.text), review.current_payload().embeds[0].fields[0].value)
                    change = FakeDiscordInteraction()
                    await buttons_by_label(review)["Change example"].callback(change)
                    chooser = change.response.edits[-1]["view"]
                    await buttons_by_label(chooser)["Next examples"].callback(FakeDiscordInteraction())
                    self.assertEqual(chooser.bilingual.page, 1)
                    choice = chooser.bilingual.choices[5]
                    menu = select_by_type(chooser, BilingualExampleMenu)
                    menu._values = [choice.value]
                    await menu.callback(FakeDiscordInteraction())
                    use = FakeDiscordInteraction()
                    await buttons_by_label(chooser)["Use this example"].callback(use)
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen)["whole"].text, choice.text)
                    self.assertEqual(len(corpus.queries), 2)
                    self.assertEqual([q.selection_policy for q in corpus.queries], ["chinese_beginner_v1", "standard"])
                finally:
                    await container.preview_tasks.aclose()
                    await container.translations.aclose()

    async def test_suggestion_translates_only_selected_example_and_manual_choice_survives(self):
        for result in (None, RuntimeError("translator unavailable")):
            with self.subTest(translation_failure=isinstance(result, Exception)):
                preview = replace(selective_preview(), language_pack_id="chinese", example_difficulty="beginner")
                sessions, sid = store_selection(preview)
                container = SelectiveViewContainer()
                translator = Translator(result)
                container.translations = service(translator)
                initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
                best = replace(custom_selective_example_candidate("best", "她走進房間。"), translation="Corpus fallback")
                other = custom_selective_example_candidate("other", "他走進房間。")
                click = FakeDiscordInteraction()
                click.message = DeliveredMessage()
                with patch("anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request", return_value={BASE_NOTE_KEY: (best, other)}) as fetch:
                    await initial.add_unsplit.callback(click)
                    review = click.message.edits[-1]["view"]
                    controls = tuple(child.custom_id for child in review.children)
                    await review.review_english_task
                    self.assertEqual(translator.calls, [((best.text,), "ZH", "en-US")])
                    self.assertEqual(tuple(child.custom_id for child in review.children), controls)
                    text = review.current_payload().embeds[0].fields[0].value
                    self.assertIn("Corpus fallback" if result else "English " + best.text, text)
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: best})
                    change = FakeDiscordInteraction()
                    await buttons_by_label(review)["Change example"].callback(change)
                    chooser = change.response.edits[-1]["view"]
                    menu = select_by_type(chooser, BilingualExampleMenu)
                    menu._values = [other.option_id]
                    await menu.callback(FakeDiscordInteraction())
                    self.assertTrue(chooser.review.disabled)
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: best})
                    use = FakeDiscordInteraction()
                    await buttons_by_label(chooser)["Use this example"].callback(use)
                    confirmed = use.response.edits[-1]["view"]
                    back = FakeDiscordInteraction()
                    await confirmed.review.callback(back)
                    final = back.response.edits[-1]["view"]
                    reopen = FakeDiscordInteraction()
                    await buttons_by_label(final)["Change example"].callback(reopen)
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: other})
                    back_to_choices = FakeDiscordInteraction()
                    await reopen.response.edits[-1]["view"].back.callback(back_to_choices)
                    again = FakeDiscordInteraction()
                    await back_to_choices.response.edits[-1]["view"].add_unsplit.callback(again)
                    review_again = again.response.edits[-1]["view"]
                    self.assertFalse(review_again.add_unsplit.disabled)
                    choices = FakeDiscordInteraction()
                    await review_again.back_to_choices(choices)
                    await choices.response.edits[-1]["view"].add_unsplit.callback(FakeDiscordInteraction())
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: other})
                    fetch.assert_called_once()
                await container.preview_tasks.aclose()
                await container.translations.aclose()

    async def test_late_translation_cannot_restore_review_after_change_example(self):
        for leave in (False, True):
            with self.subTest(leave=leave):
                preview = replace(selective_preview(), language_pack_id="chinese", example_difficulty="beginner")
                sessions, sid = store_selection(preview)
                container = SelectiveViewContainer()
                held = HeldExecutor()
                container.translations = service(Translator(), held, wait_seconds=0)
                initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
                best = custom_selective_example_candidate("best", "她走進房間。")
                click = FakeDiscordInteraction()
                click.message = DeliveredMessage()
                with patch("anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request", return_value={BASE_NOTE_KEY: (best,)}):
                    await initial.add_unsplit.callback(click)
                review = click.message.edits[-1]["view"]
                try:
                    await held.started.wait()
                    self.assertIn("Translating English", review.current_payload().embeds[0].fields[0].value)
                    before = len(click.message.edits)
                    intruder = FakeDiscordInteraction(user_id=999)
                    await buttons_by_label(review)["Change example"].callback(intruder)
                    self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
                    if leave:
                        await buttons_by_label(review)["Change example"].callback(FakeDiscordInteraction())
                    held.release.set()
                    await container.translations.aclose()
                    await asyncio.gather(review.review_english_task, return_exceptions=True)
                    self.assertEqual(len(click.message.edits), before + (not leave))
                    self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: best})
                finally:
                    held.release.set()
                    await container.preview_tasks.aclose()
                    await container.translations.aclose()

    async def test_beginner_missing_card_opens_chooser_and_japanese_remains_manual(self):
        for language in ("chinese", "japanese"):
            with self.subTest(language=language):
                original = selective_preview()
                preview = replace(original, language_pack_id=language, example_difficulty="beginner",
                    bundles=original.bundles * 2,
                    unsplit_target_identities=((0, BASE_NOTE_KEY, "Verb"), (1, "second", "Verb")))
                sessions, sid = store_selection(preview)
                container = SelectiveViewContainer()
                initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
                best = custom_selective_example_candidate("best", "她走進房間。")
                click = FakeDiscordInteraction()
                with patch("anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request", return_value={BASE_NOTE_KEY: (best,), "second": ()}):
                    await initial.add_unsplit.callback(click)
                chooser = click.message.edits[-1]["view"]
                self.assertTrue(chooser.review.disabled)
                draft = sessions.get(sid).unsplit_examples
                self.assertEqual(draft.index, 1 if language == "chinese" else 0)
                self.assertEqual(dict(draft.chosen), {BASE_NOTE_KEY: best} if language == "chinese" else {})
                if language == "chinese":
                    self.assertFalse(chooser.generate.disabled)
                await container.preview_tasks.aclose()
                await container.translations.aclose()

    async def test_rapid_keep_clicks_share_lookup_and_all_entries_receive_defaults(self):
        original = selective_preview()
        preview = replace(original, language_pack_id="chinese", example_difficulty="beginner",
            bundles=original.bundles * 2,
            unsplit_target_identities=((0, BASE_NOTE_KEY, "Verb"), (1, "second", "Verb")))
        sessions, sid = store_selection(preview)
        container = SelectiveViewContainer()
        held = HeldExecutor()
        get = container.get
        container.get = lambda dependency: held if dependency is LookupExecutor else get(dependency)
        initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
        best = custom_selective_example_candidate("best", "她走進房間。")
        second = custom_selective_example_candidate("second", "他走進房間。")
        click = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request", return_value={BASE_NOTE_KEY: (best,), "second": (second,)}) as fetch:
            work = asyncio.create_task(initial.add_unsplit.callback(click))
            try:
                await held.started.wait()
                self.assertIn("Finding examples", click.response.edits[-1]["content"])
                duplicate = FakeDiscordInteraction()
                await initial.add_unsplit.callback(duplicate)
                self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
                self.assertEqual(len(held.users), 1)
                held.release.set()
                await work
                review = click.message.edits[-1]["view"]
                self.assertEqual(review.add_unsplit.label, "Save 2 cards")
                self.assertFalse(review.add_unsplit.disabled)
                self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen), {BASE_NOTE_KEY: best, "second": second})
                self.assertEqual(sum(f.name.startswith("Card ") for f in review.current_payload().embeds[0].fields), 2)
                fetch.assert_called_once()
            finally:
                held.release.set()
                await work
                await container.preview_tasks.aclose()
                await container.translations.aclose()

    async def test_generation_is_visible_and_rapid_clicks_do_not_submit_twice(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import HeldExecutor

        sessions, sid = store_selection(selective_preview())
        container = SelectiveViewContainer()
        initial = SelectiveAddPreviewView(sid, sessions=sessions, container=container, context=selective_context())
        opened = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request", return_value={BASE_NOTE_KEY: ()}):
            await initial.add_unsplit.callback(opened)
        view = opened.message.edits[-1]["view"]
        held = HeldExecutor()
        get = container.get
        container.get = lambda dependency: held if dependency is ProviderExecutor else get(dependency)
        click = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.unsplit_examples.generate_unsplit_examples_for_request", return_value=()):
            work = asyncio.create_task(view.generate.callback(click))
            try:
                await held.started.wait()
                self.assertIn("Generating examples", click.response.edits[-1]["content"])
                self.assertTrue(all(item.disabled for item in click.response.edits[-1]["view"].children))
                duplicate = FakeDiscordInteraction()
                await view.generate.callback(duplicate)
                self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
                self.assertIn("loading", duplicate.response.sent_messages[-1]["content"])
                self.assertEqual(len(held.users), 1)
                self.assertTrue(sessions.get(sid).refreshing)
            finally:
                held.release.set()
                await work
        self.assertFalse(sessions.get(sid).refreshing)
        self.assertIn("No examples were generated", click.message.edits[-1]["content"])
        self.assertFalse(click.message.edits[-1]["view"].generate.disabled)
        await container.preview_tasks.aclose()
        await container.translations.aclose()

    async def test_expired_session_during_lookup_reports_privately_without_redrawing(
        self,
    ):
        sessions, sid = store_selection(selective_preview())
        current_time = sessions.store.clock()
        sessions.store.clock = lambda: current_time
        container = SelectiveViewContainer()
        get = container.get

        class ExpiringLookup:
            async def run(self, *args, **kwargs):
                nonlocal current_time
                current_time += sessions.store.retention_seconds + 1
                return {BASE_NOTE_KEY: ()}

        container.get = lambda dependency: (
            ExpiringLookup() if dependency is LookupExecutor else get(dependency)
        )
        view = SelectiveAddPreviewView(
            sid, sessions=sessions, container=container, context=selective_context()
        )
        interaction = FakeDiscordInteraction()
        await view.add_unsplit.callback(interaction)
        self.assertTrue(interaction.followup.sent[-1]["ephemeral"])
        self.assertIn("no longer current", interaction.followup.sent[-1]["content"])
        self.assertEqual(interaction.message.edits, [])
        await container.preview_tasks.aclose()

    async def test_beginner_suggests_while_advanced_chooses_before_explicit_save(
        self,
    ):
        for difficulty in ("beginner", "advanced"):
            original = selective_preview()
            definitions = ("to walk on tiptoe", "to move quietly and cautiously")
            preview = replace(
                original,
                term="躡手躡腳",
                primary="躡手躡腳",
                secondary="蹑手蹑脚",
                language_pack_id="chinese",
                example_difficulty=difficulty,
                bundles=(replace(original.bundles[0], definitions=definitions),),
                options=(
                    replace(original.options[0], definition=definitions[0]),
                    replace(
                        original.options[0],
                        option_id="second",
                        sense_index=2,
                        definition=definitions[1],
                    ),
                ),
            )
            sessions, sid = store_selection(preview)
            container = SelectiveViewContainer()
            view = SelectiveAddPreviewView(
                sid, sessions=sessions, container=container, context=selective_context()
            )
            candidate = custom_selective_example_candidate(
                BASE_NOTE_KEY, "她躡手躡腳地走進房間，怕吵醒孩子。"
            )
            interaction = FakeDiscordInteraction()
            with (
                patch(
                    "anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request",
                    return_value={BASE_NOTE_KEY: (candidate,)},
                ),
                patch(
                    "anki_builder_app.interfaces.discord.workflows.selective_add.preview.save_reviewed_unsplit_for_request",
                    return_value=sentinel.summary,
                ) as save,
                patch(
                    "anki_builder_app.interfaces.discord.workflows.selective_add.preview.send_add_cards_summary_with_actions",
                    new_callable=AsyncMock,
                ),
            ):
                await view.add_unsplit.callback(interaction)
                chooser = interaction.message.edits[-1]["view"]
                self.assertFalse(save.called)
                self.assertEqual(sessions.get(sid).selection.selected_option_ids, ())
                self.assertEqual(
                    sessions.get(sid).unsplit_examples.targets[0].definitions,
                    definitions,
                )
                if difficulty == "beginner":
                    final = chooser
                    self.assertTrue(sessions.get(sid).unsplit_examples.complete)
                    self.assertIn("Change example", buttons_by_label(final))
                    self.assertIn(candidate.text, final.current_payload().embeds[0].fields[0].value)
                else:
                    self.assertIn("Show English", buttons_by_label(chooser))
                    menu = select_by_type(chooser, BilingualExampleMenu)
                    menu._values = [candidate.option_id]
                    await menu.callback(FakeDiscordInteraction())
                    self.assertFalse(sessions.get(sid).unsplit_examples.complete)
                    use = FakeDiscordInteraction()
                    await buttons_by_label(chooser)["Use this example"].callback(use)
                    confirmed = use.response.edits[-1]["view"]
                    review = FakeDiscordInteraction()
                    await confirmed.review.callback(review)
                    final = review.response.edits[-1]["view"]
                self.assertFalse(save.called)
                self.assertIs(final.add_unsplit.style, discord.ButtonStyle.success)
                await final.add_unsplit.callback(FakeDiscordInteraction())
                save.assert_called_once()
                self.assertEqual(save.call_args.args[4], {BASE_NOTE_KEY: candidate})
                self.assertEqual(
                    save.call_args.args[2].bundles[0].definitions, definitions
                )
            await container.preview_tasks.aclose()
            await container.translations.aclose()

    async def test_old_chooser_and_other_user_cannot_confirm_after_switching_routes(
        self,
    ):
        preview = replace(
            selective_preview(),
            language_pack_id="chinese",
            example_difficulty="advanced",
        )
        sessions, sid = store_selection(preview)
        container = SelectiveViewContainer()
        view = SelectiveAddPreviewView(
            sid, sessions=sessions, container=container, context=selective_context()
        )
        candidate = custom_selective_example_candidate(BASE_NOTE_KEY, "原句。")
        interaction = FakeDiscordInteraction()
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.preview.fetch_unsplit_examples_for_request",
            return_value={BASE_NOTE_KEY: (candidate,)},
        ):
            await view.add_unsplit.callback(interaction)
        chooser = interaction.message.edits[-1]["view"]
        menu = select_by_type(chooser, BilingualExampleMenu)
        menu._values = [candidate.option_id]
        intruder = FakeDiscordInteraction(user_id=999)
        await menu.callback(intruder)
        self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
        await chooser.back.callback(FakeDiscordInteraction())
        stale = FakeDiscordInteraction()
        await menu.callback(stale)
        self.assertTrue(stale.response.sent_messages[-1]["ephemeral"])
        self.assertIsNone(sessions.get(sid).unsplit_examples)
        await container.preview_tasks.aclose()


class UnsplitAiChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_with_corpus_preserves_default_and_returns_to_corpus(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import ResultExecutor
        from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection, unsplit_example_targets
        from anki_builder_app.interfaces.discord.workflows.selective_add.unsplit_examples import UnsplitExampleSelectionView
        for difficulty in ("beginner", "advanced"):
            preview = replace(selective_preview(), language_pack_id="chinese", example_difficulty=difficulty)
            sessions, sid = store_selection(preview)
            corpus = custom_selective_example_candidate("corpus", "我今天买了两本书。")
            ai = replace(corpus, option_id="ai", text="我想买一本中文书。", source_label="AI generated")
            draft = UnsplitExampleSelection(unsplit_example_targets(preview), ((BASE_NOTE_KEY, (corpus,)),)).choose(corpus.option_id)
            sessions.update_unsplit(sid, expected_revision=sessions.get(sid).selection_revision, transition=lambda _, draft=draft: draft)
            container = SelectiveViewContainer()
            generator = ResultExecutor((ai,))
            get = container.get
            container.get = lambda dependency, get=get, generator=generator: generator if dependency is ProviderExecutor else get(dependency)
            view = UnsplitExampleSelectionView(sid, sessions=sessions, container=container, context=selective_context(), review_factory=lambda: None, back_factory=lambda: None)
            try:
                self.assertFalse(view.generate.disabled)
                click = FakeDiscordInteraction()
                await view.generate.callback(click)
                current = click.message.edits[-1]["view"]
                self.assertEqual(current.bilingual.choices[0].text, ai.text)
                self.assertEqual(dict(sessions.get(sid).unsplit_examples.chosen)[BASE_NOTE_KEY], corpus)
                back = FakeDiscordInteraction()
                await buttons_by_label(current)["Back to corpus examples"].callback(back)
                self.assertEqual(back.response.edits[-1]["view"].bilingual.choices[0].text, corpus.text)
            finally:
                await container.preview_tasks.aclose()
                await container.translations.aclose()
