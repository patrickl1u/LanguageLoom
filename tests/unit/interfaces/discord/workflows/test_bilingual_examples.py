"""Bilingual chooser behavior through the real add view and delivery adapter."""

import asyncio
from dataclasses import replace
import unittest

from discord.ui.view import ViewStore

from anki_builder_app.interfaces.discord.presentation import send_discord_payload
from anki_builder_app.interfaces.discord.presentation.chinese import (
    ChineseDisplayFormatter,
)
from anki_builder_app.interfaces.discord.workflows.bilingual_examples import (
    BilingualExampleMenu,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.examples import (
    ExampleSelectionView,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction, FakeDiscordMessage
from tests.helpers.selective_add_views import (
    SelectiveViewContainer,
    buttons_by_label,
    select_by_type,
    selective_context,
    selective_preview,
    store_selection,
    OPTION_ID,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
)
from tests.helpers.example_translations import Translator, HeldExecutor, service


def chooser(
    *, translator=None, executor=None, mode="both", difficulty="beginner", meanings=1
):
    preview = replace(
        selective_preview(), example_difficulty=difficulty, language_pack_id="chinese"
    )
    first = preview.options[0]
    additional = tuple(
        replace(
            first, option_id=f"b0:s{i}", sense_index=i,
            note_key=f"{first.base_note_key}|sense|{i}",
        )
        for i in range(2, meanings + 1)
    )
    preview = replace(preview, options=(first, *additional))
    sessions, session_id = store_selection(
        preview, selected_option_ids=tuple(o.option_id for o in preview.options)
    )
    candidates = tuple(
        SelectiveExampleCandidate(
            f"{OPTION_ID}:{i}",
            f"學習第{i}句。",
            f"Corpus {i}",
            "corpus",
            "all",
            "corpus",
            "",
        )
        for i in range(12)
    )
    groups = {OPTION_ID: candidates}
    for option in preview.options[1:]:
        groups[option.option_id] = tuple(
            replace(
                c, option_id=f"{option.option_id}:{i}",
                text=f"{option.sense_index}: {c.text}",
            )
            for i, c in enumerate(candidates)
        )
    sessions.update(session_id, lambda s: s.begin_examples(groups))
    container = SelectiveViewContainer()
    container.translations = service(translator, executor)
    view = ExampleSelectionView(
        session_id, sessions=sessions, container=container, context=selective_context()
    )
    view.bilingual.display = lambda: ChineseDisplayFormatter(mode, "zh")
    return view, container, sessions, session_id, candidates


class RecordingViewStore(ViewStore):
    """Await real SDK dispatch without a gateway or timer sleeps."""

    def __init__(self):
        super().__init__(None)
        self.dispatched = []

    def add_task(self, task):
        self.dispatched.append(task)
        super().add_task(task)


class DispatchingMessage(FakeDiscordMessage):
    """Fake Discord transport retaining the components a client actually saw."""

    def __init__(self):
        super().__init__()
        self.store = RecordingViewStore()
        self.views = set()

    async def edit(self, content="", **kwargs):
        view = kwargs["view"]
        self.edits.append({"content": content, **kwargs, "components": view.to_components()})
        self.views.add(view)
        self.store.add_view(view, self.id)
        return self

    def component(self, label=None, *, snapshot=None):
        payload = self.edits[-1] if snapshot is None else snapshot
        return next(
            component
            for row in payload["components"]
            for component in row["components"]
            if (component.get("label") == label if label else component["type"] == 3)
        )

    async def click(self, component, *, values=(), user_id=123):
        interaction = FakeDiscordInteraction(message=self, user_id=user_id)
        record_edit = interaction.response.edit_message

        async def edit(**kwargs):
            await record_edit(**kwargs)
            return await self.edit(**kwargs)

        interaction.response.edit_message = edit
        interaction.data = {
            "component_type": component["type"],
            "custom_id": component["custom_id"],
            "values": list(values),
        }
        before = len(self.store.dispatched)
        self.store.dispatch_view(component["type"], component["custom_id"], interaction)
        await asyncio.gather(*self.store.dispatched[before:])
        return interaction

    def close(self):
        for view in self.views:
            view.stop()


class BilingualChooserTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_projection_shares_fresh_display_between_menu_and_embed(self):
        view, container, _, _, candidates = chooser()
        self.addCleanup(view.stop)
        self.addAsyncCleanup(container.preview_tasks.aclose)
        self.assertEqual(
            [option.value for option in view.bilingual.menu.options],
            [candidate.option_id for candidate in candidates[:5]],
        )
        modes = iter(("simplified", "traditional"))
        calls = []

        def display():
            mode = next(modes)
            calls.append(mode)
            return ChineseDisplayFormatter(mode, "zh")

        base = view.current_payload()
        view.bilingual.display = display
        for expected in ("学习", "學習"):
            payload = view.presentation_payload(base)
            self.assertIn(expected, view.bilingual.menu.options[0].label)
            self.assertIn(expected, payload.embeds[0].fields[0].value)
        self.assertEqual(calls, ["simplified", "traditional"])
        self.assertEqual(view.bilingual.choices[0].text, candidates[0].text)
        self.assertEqual(view.bilingual.menu.options[0].value, candidates[0].option_id)

    async def test_display_changes_preserve_page_preview_and_original_confirmation(self):
        view, container, sessions, sid, candidates = chooser()
        self.addCleanup(view.stop)
        self.addAsyncCleanup(container.translations.aclose)
        self.addAsyncCleanup(container.preview_tasks.aclose)
        cache = view.bilingual.cache
        cache.english.update({c.text: f"English {i}" for i, c in enumerate(candidates)})
        await buttons_by_label(view)["Next examples"].callback(FakeDiscordInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        menu._values = [candidates[6].option_id]
        await menu.callback(FakeDiscordInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        revision = view.bilingual.revision
        original_choices = view.bilingual.choices
        original_cache = dict(cache.english)
        captures = []

        async def capture_full_text(**kwargs):
            self.assertTrue(kwargs["ephemeral"])
            captures.append(kwargs["file"].fp.read().decode("utf-8"))

        for mode, expected in (("simplified", "学习第6句。"), ("traditional", "學習第6句。"), ("both", "學習第6句。")):
            with self.subTest(mode=mode):
                view.bilingual.display = lambda mode=mode: ChineseDisplayFormatter(mode, "zh")
                payload = view.current_payload()
                self.assertEqual(payload.embeds[0].fields[0].value, expected)
                self.assertEqual(view.bilingual.page, 1)
                self.assertEqual(view.bilingual.revision, revision)
                self.assertIs(view.bilingual.menu, menu)
                self.assertEqual([o.value for o in menu.options], [c.option_id for c in candidates[5:10]])
                self.assertIn(expected, menu.options[1].label)
                self.assertEqual(view.bilingual.preview.value, candidates[6].option_id)
                interaction = FakeDiscordInteraction()
                interaction.response.send_message = capture_full_text
                await buttons_by_label(view)["Full text"].callback(interaction)
                self.assertEqual(captures[-1], expected + "\n\nEnglish 6\n\nSource: corpus")
                self.assertEqual(view.bilingual.choices, original_choices)
                self.assertEqual(cache.english, original_cache)

        await buttons_by_label(view)["Use this example"].callback(FakeDiscordInteraction())
        self.assertEqual(sessions.get(sid).selection.selected_examples[OPTION_ID], candidates[6])

    async def test_visible_pagination_survives_cached_translation_after_meaning_round_trip(self):
        view, container, sessions, sid, candidates = chooser(translator=Translator(), meanings=3)
        self.addAsyncCleanup(container.translations.aclose)
        self.addAsyncCleanup(container.preview_tasks.aclose)
        message = DispatchingMessage()
        self.addCleanup(message.close)
        await send_discord_payload(message.edit, view.current_payload(), view=view)
        await view.bilingual.task
        await message.click(message.component("Next meaning"))
        await message.edits[-1]["view"].bilingual.task
        before_return = len(message.edits)
        await message.click(message.component("Previous meaning"))
        returned = message.edits[before_return]
        visible_next = message.component("Next examples", snapshot=returned)
        await returned["view"].bilingual.task
        before_paging = sessions.get(sid).selection
        for step, (label, start, end) in enumerate((
            ("Next examples", 5, 10),
            ("Next examples", 10, 12),
            ("Previous examples", 5, 10),
            ("Previous examples", 0, 5),
        )):
            component = visible_next if step == 0 else message.component(label)
            click = await message.click(component)
            self.assertTrue(
                click.response.edits, "Displayed pagination button must be acknowledged"
            )
            embed = message.edits[-1]["embeds"][0]
            self.assertIn("Choose Example 1/3", embed.title)
            self.assertIn(f"{start + 1}–{end} of 12", embed.footer.text)
            self.assertEqual(
                [o["value"] for o in message.component()["options"]],
                [c.option_id for c in candidates[start:end]],
            )
            self.assertEqual(
                [f.name.split(".")[0] for f in embed.fields],
                [str(i) for i in range(start + 1, end + 1)],
            )
        self.assertEqual(sessions.get(sid).selection, before_paging)
        self.assertEqual(len(container.translations.translator.calls), 2)
        await message.click(message.component(), values=(candidates[1].option_id,))
        await message.click(message.component("Use this example"))
        await message.edits[-1]["view"].bilingual.task
        await message.click(message.component("Previous meaning"))
        await message.edits[-1]["view"].bilingual.task
        self.assertEqual(sessions.get(sid).selection.selected_examples[OPTION_ID], candidates[1])
        self.assertIn("Selected: example 2", message.edits[-1]["embeds"][0].footer.text)

    async def test_visible_menu_survives_delayed_english_and_fallback(self):
        for difficulty, result in (
            ("beginner", None),
            ("beginner", RuntimeError("unavailable")),
            ("advanced", None),
        ):
            with self.subTest(difficulty=difficulty, fallback=isinstance(result, Exception)):
                executor = HeldExecutor()
                view, container, sessions, sid, candidates = chooser(
                    translator=Translator(result), executor=executor, difficulty=difficulty,
                )
                message = DispatchingMessage()
                self.addCleanup(message.close)
                self.addAsyncCleanup(container.translations.aclose)
                self.addAsyncCleanup(container.preview_tasks.aclose)
                try:
                    await send_discord_payload(message.edit, view.current_payload(), view=view)
                    start = 5 if difficulty == "advanced" else 0
                    if difficulty == "advanced":
                        await message.click(message.component("Next examples"))
                        await message.click(message.component("Show English"))
                    await executor.started.wait()
                    visible_menu = message.component()
                    executor.release.set()
                    await view.bilingual.task
                    expected = (
                        f"Corpus {start}" if isinstance(result, Exception)
                        else f"English {candidates[start].text}"
                    )
                    self.assertEqual(message.component()["options"][0]["description"], expected)
                    self.assertIn(expected, message.edits[-1]["embeds"][0].fields[0].value)
                    self.assertIn(
                        f"{start + 1}–{start + 5} of 12",
                        message.edits[-1]["embeds"][0].footer.text,
                    )
                    candidate = candidates[start + 1]
                    intruder = await message.click(
                        visible_menu, values=(candidate.option_id,), user_id=999
                    )
                    self.assertTrue(intruder.response.sent_messages)
                    self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
                    chosen = await message.click(visible_menu, values=(candidate.option_id,))
                    self.assertTrue(chosen.response.edits, "Displayed menu must still open a preview")
                    self.assertEqual(message.edits[-1]["embeds"][0].fields[0].value, candidate.text)
                    self.assertEqual(sessions.get(sid).selection.selected_examples, {})
                finally:
                    executor.release.set()
                    await container.preview_tasks.aclose()
                    await container.translations.aclose()

    async def test_late_translation_cannot_restore_a_departed_meaning(self):
        executor = HeldExecutor()
        view, container, sessions, sid, _ = chooser(
            translator=Translator(), executor=executor, meanings=3
        )
        self.addAsyncCleanup(container.translations.aclose)
        self.addAsyncCleanup(container.preview_tasks.aclose)
        message = DispatchingMessage()
        self.addCleanup(message.close)
        try:
            await send_discord_payload(message.edit, view.current_payload(), view=view)
            await executor.started.wait()
            before_navigation = len(message.edits)
            await message.click(message.component("Next meaning"))
            current = message.edits[-1]["view"]
            executor.release.set()
            await asyncio.gather(view.bilingual.task, current.bilingual.task)
            self.assertTrue(all(
                "Choose Example 2/3" in edit["embeds"][0].title
                for edit in message.edits[before_navigation:]
            ))
            click = await message.click(message.component("Next examples"))
            self.assertTrue(click.response.edits)
            self.assertIn("6–10 of 12", message.edits[-1]["embeds"][0].footer.text)
            self.assertEqual(sessions.get(sid).selection.selected_examples, {})
        finally:
            executor.release.set()

    async def test_pending_english_settles_after_display_deadline_without_new_click(self):
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import ExampleChoice
        executor = HeldExecutor()
        view, container, sessions, sid, candidates = chooser(translator=Translator(), executor=executor)
        container.translations.wait_seconds = 0
        view.bilingual.choices = tuple(ExampleChoice(c.option_id, c.text, "", c.source_label) for c in candidates)
        view.bilingual.refresh()
        self.assertIn("Translating English", str(view.current_payload()))
        message = await send_discord_payload(FakeDiscordInteraction().followup.send, view.current_payload(), view=view)
        try:
            await executor.started.wait()
            self.assertFalse(view.bilingual.task.done())
        finally:
            executor.release.set()
            await view.bilingual.task
        self.assertIn("English", str(message.edits[-1]["embeds"][0].to_dict()))
        self.assertNotIn("Translating English", str(message.edits[-1]["embeds"][0].to_dict()))
        self.assertEqual(len(executor.users), 1)
        await container.preview_tasks.aclose()
        await container.translations.aclose()

    async def test_full_translation_cache_settles_without_claiming_work_is_running(self):
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import ExampleChoice
        translator = Translator()
        view, container, sessions, sid, candidates = chooser(translator=translator)
        view.bilingual.cache.english.update((f"cached {i}", "English") for i in range(256))
        view.bilingual.choices = tuple(ExampleChoice(c.option_id, c.text, "", c.source_label) for c in candidates)
        view.bilingual.refresh()
        message = await send_discord_payload(FakeDiscordInteraction().followup.send, view.current_payload(), view=view)
        await view.bilingual.task
        rendered = str(message.edits[-1]["embeds"][0].to_dict())
        self.assertIn("English translation unavailable.", rendered)
        self.assertNotIn("Translating English", rendered)
        self.assertEqual(translator.calls, [])
        self.assertEqual(len(view.bilingual.cache.english), 256)
        await container.preview_tasks.aclose()
        await container.translations.aclose()

    async def test_advanced_requests_english_only_on_demand_and_keeps_original_choices(self):
        translator = Translator(tuple(f"English {i}" for i in range(12)))
        view, container, sessions, sid, candidates = chooser(translator=translator, difficulty="advanced")
        await send_discord_payload(FakeDiscordInteraction().followup.send, view.current_payload(), view=view)
        self.assertEqual(translator.calls, [])
        self.assertIsNone(view.bilingual.task)
        self.assertIsNone(select_by_type(view, BilingualExampleMenu).options[0].description)
        await buttons_by_label(view)["Show English"].callback(FakeDiscordInteraction())
        await view.bilingual.task
        self.assertEqual(len(translator.calls), 1)
        self.assertEqual(select_by_type(view, BilingualExampleMenu).options[0].description, "English 0")
        await buttons_by_label(view)["Hide English"].callback(FakeDiscordInteraction())
        self.assertIsNone(select_by_type(view, BilingualExampleMenu).options[0].description)
        await buttons_by_label(view)["Show English"].callback(FakeDiscordInteraction())
        await view.bilingual.task
        self.assertEqual(len(translator.calls), 1)
        next_view = ExampleSelectionView(sid, sessions=sessions, container=container, context=selective_context())
        self.assertIn("Hide English", buttons_by_label(next_view))
        self.assertEqual(next_view.selection.current_examples(limit=25), candidates)
        await container.preview_tasks.aclose()
        await container.translations.aclose()

    async def test_delivery_batches_all_choices_and_updates_embed_and_dropdown_with_generated_english(
        self,
    ):
        translator = Translator(tuple(f"Translated {i}" for i in range(12)))
        view, container, sessions, sid, candidates = chooser(translator=translator)
        interaction = FakeDiscordInteraction()
        message = await send_discord_payload(
            interaction.followup.send, view.current_payload(), view=view
        )
        await view.bilingual.task
        self.assertEqual(
            translator.calls, [(tuple(c.text for c in candidates), "ZH", "en-US")]
        )
        fields = message.edits[-1]["embeds"][0].fields
        self.assertEqual(len(fields), 5)
        self.assertIn("Translated 0", fields[0].value)
        self.assertNotIn("Corpus 0", fields[0].value)
        self.assertEqual(
            select_by_type(view, BilingualExampleMenu).options[0].description,
            "Translated 0",
        )
        await buttons_by_label(view)["Next examples"].callback(FakeDiscordInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        self.assertEqual(menu.options[0].value, candidates[5].option_id)
        menu._values = [candidates[6].option_id]
        await menu.callback(FakeDiscordInteraction())
        self.assertEqual(sessions.get(sid).selection.selected_examples, {})
        await buttons_by_label(view)["Back to examples"].callback(
            FakeDiscordInteraction()
        )
        self.assertEqual(
            select_by_type(view, BilingualExampleMenu).options[0].value,
            candidates[5].option_id,
        )
        self.assertEqual(
            sessions.get(sid).selection.current_examples(limit=25), candidates
        )
        self.assertEqual(len(translator.calls), 1)
        await container.preview_tasks.aclose()

    async def test_late_translation_cannot_overwrite_a_new_selection_or_deleted_session(
        self,
    ):
        for delete in (False, True):
            executor = HeldExecutor()
            view, container, sessions, sid, candidates = chooser(
                translator=Translator(), executor=executor
            )
            interaction = FakeDiscordInteraction()
            message = await send_discord_payload(
                interaction.followup.send, view.current_payload(), view=view
            )
            await executor.started.wait()
            if delete:
                sessions.discard(sid)
            else:
                menu = select_by_type(view, BilingualExampleMenu)
                menu._values = [candidates[0].option_id]
                await menu.callback(FakeDiscordInteraction())
            executor.release.set()
            await view.bilingual.task
            self.assertEqual(message.edits, [])
            await container.preview_tasks.aclose()
            await container.translations.aclose()

    async def test_recovery_notice_survives_translation_and_page_changes(self):
        view, container, _, _, _ = chooser(translator=Translator())
        notice = "Anki changed after this preview. Review the refreshed card states before saving."
        payload = replace(view.current_payload(), content=notice)
        message = await send_discord_payload(
            FakeDiscordInteraction().followup.send,
            payload,
            view=view,
        )
        self.assertEqual(message.payload["content"], notice)
        await view.bilingual.task
        self.assertEqual(message.payload["content"], notice)
        interaction = FakeDiscordInteraction()
        await buttons_by_label(view)["Next examples"].callback(interaction)
        edited = interaction.response.edits[-1]
        self.assertEqual(edited["content"], notice)
        self.assertIn("6–10 of 12", edited["embeds"][0].footer.text)
        await container.preview_tasks.aclose()

    async def test_confirmed_choice_remains_visible_while_previewing_a_replacement(
        self,
    ):
        view, _, sessions, sid, candidates = chooser()
        await buttons_by_label(view)["Next examples"].callback(FakeDiscordInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        menu._values = [candidates[6].option_id]
        await menu.callback(FakeDiscordInteraction())
        confirmed = FakeDiscordInteraction()
        await buttons_by_label(view)["Use this example"].callback(confirmed)
        current = confirmed.response.edits[-1]["view"]
        self.assertFalse(current.finalize.disabled)
        self.assertIn(
            "Selected: example 7", current.current_payload().embeds[0].footer
        )
        await buttons_by_label(current)["Next examples"].callback(
            FakeDiscordInteraction()
        )
        menu = select_by_type(current, BilingualExampleMenu)
        self.assertEqual(
            [o.value for o in menu.options if o.default], [candidates[6].option_id]
        )
        self.assertIn("Selected", current.current_payload().embeds[0].fields[1].name)
        menu._values = [candidates[7].option_id]
        await menu.callback(FakeDiscordInteraction())
        self.assertTrue(current.finalize.disabled)
        self.assertEqual(
            sessions.get(sid).selection.selected_examples[OPTION_ID], candidates[6]
        )
        await buttons_by_label(current)["Back to examples"].callback(
            FakeDiscordInteraction()
        )
        self.assertFalse(current.finalize.disabled)
        menu = select_by_type(current, BilingualExampleMenu)
        self.assertEqual(
            [o.value for o in menu.options if o.default], [candidates[6].option_id]
        )

    async def test_script_projection_precedes_limits_and_never_changes_actions(self):
        for mode, expected in (
            ("both", "學習"),
            ("simplified", "学习"),
            ("traditional", "學習"),
        ):
            view, container, sessions, sid, candidates = chooser(mode=mode)
            menu = select_by_type(view, BilingualExampleMenu)
            view.bilingual.refresh()
            view.current_payload()
            menu = select_by_type(view, BilingualExampleMenu)
            self.assertIn(expected, menu.options[0].label)
            self.assertEqual(menu.options[0].value, candidates[0].option_id)
            menu._values = [candidates[0].option_id]
            await menu.callback(FakeDiscordInteraction())
            await buttons_by_label(view)["Use this example"].callback(
                FakeDiscordInteraction()
            )
            self.assertEqual(
                sessions.get(sid).selection.selected_examples[OPTION_ID], candidates[0]
            )


class ManualGenerationJourneyTests(unittest.IsolatedAsyncioTestCase):
    async def test_chinese_generation_preserves_confirmed_corpus_and_can_return_to_it(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import ResultExecutor
        for difficulty in ("beginner", "advanced"):
            with self.subTest(difficulty=difficulty):
                view, container, sessions, sid, corpus = chooser(difficulty=difficulty)
                sessions.update(sid, lambda s, corpus=corpus: s.choose_example(corpus[0].option_id))
                view = ExampleSelectionView(sid, sessions=sessions, container=container, context=selective_context())
                generated = replace(corpus[0], option_id="llm:0", text="我喜欢学习中文。", source_label="AI generated", source_filter="llm")
                generator = ResultExecutor((generated,))
                original_get = container.get
                container.get = lambda dependency, get=original_get, generator=generator: generator if dependency is ProviderExecutor else get(dependency)
                try:
                    self.assertFalse(buttons_by_label(view)["Generate AI examples"].disabled)
                    click = FakeDiscordInteraction()
                    await buttons_by_label(view)["Generate AI examples"].callback(click)
                    self.assertIn("Generating examples", click.response.edits[-1]["content"])
                    ai_view = click.message.edits[-1]["view"]
                    self.assertEqual([c.text for c in ai_view.bilingual.choices], [generated.text])
                    self.assertIn("Your selected sentence is unchanged", str(ai_view.current_payload()))
                    self.assertEqual(sessions.get(sid).selection.selected_examples[OPTION_ID], corpus[0])
                    back = FakeDiscordInteraction()
                    await buttons_by_label(ai_view)["Back to corpus examples"].callback(back)
                    corpus_view = back.response.edits[-1]["view"]
                    self.assertEqual([c.text for c in corpus_view.bilingual.choices], [c.text for c in corpus])
                    stale = FakeDiscordInteraction()
                    await buttons_by_label(ai_view)["Back to corpus examples"].callback(stale)
                    self.assertTrue(stale.response.sent_messages[-1]["ephemeral"])
                    again = FakeDiscordInteraction()
                    await buttons_by_label(corpus_view)["Show AI examples"].callback(again)
                    current = again.response.edits[-1]["view"]
                    candidate = current.bilingual.choices[0]
                    menu = select_by_type(current, BilingualExampleMenu)
                    menu._values = [candidate.value]
                    await menu.callback(FakeDiscordInteraction())
                    self.assertEqual(sessions.get(sid).selection.selected_examples[OPTION_ID], corpus[0])
                    await buttons_by_label(current)["Use this example"].callback(FakeDiscordInteraction())
                    self.assertEqual(sessions.get(sid).selection.selected_examples[OPTION_ID].text, generated.text)
                finally:
                    await container.preview_tasks.aclose()
                    await container.translations.aclose()

    async def test_intruder_duplicate_and_late_generation_cannot_publish(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        view, container, sessions, sid, corpus = chooser()
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        class Generator:
            async def run(self, user, operation, *args, **kwargs):
                calls.append(user)
                started.set()
                await release.wait()
                return (replace(corpus[0], text="我正在学习。", option_id="ai"),)
        generator = Generator()
        original_get = container.get
        container.get = lambda dependency, get=original_get, generator=generator: generator if dependency is ProviderExecutor else get(dependency)
        intruder = FakeDiscordInteraction(user_id=999)
        await buttons_by_label(view)["Generate AI examples"].callback(intruder)
        self.assertEqual(calls, [])
        click = FakeDiscordInteraction()
        work = asyncio.create_task(buttons_by_label(view)["Generate AI examples"].callback(click))
        try:
            await started.wait()
            duplicate = FakeDiscordInteraction()
            await buttons_by_label(view)["Generate AI examples"].callback(duplicate)
            self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
            self.assertEqual(len(calls), 1)
            sessions.update(sid, lambda s: s)
            release.set()
            await work
            self.assertEqual(sessions.get(sid).selection.examples_by_option[OPTION_ID], corpus)
            self.assertTrue(click.followup.sent[-1]["ephemeral"])
        finally:
            release.set()
            await work
            await container.preview_tasks.aclose()
            await container.translations.aclose()

    async def test_harder_note_is_beginner_only_and_not_shown_for_simple_choices(self):
        for difficulty, harder, expected in (("beginner", True, True), ("advanced", True, False), ("beginner", False, False)):
            view, container, sessions, sid, corpus = chooser(difficulty=difficulty)
            text = "这是一个需要很多背景知识才能理解的例句，而且它还包括好几个不同的复杂概念。" if harder else "我每天学习中文。"
            sessions.update(sid, lambda s, corpus=corpus, text=text: s.begin_examples({OPTION_ID: (replace(corpus[0], text=text),)}))
            view = ExampleSelectionView(sid, sessions=sessions, container=container, context=selective_context())
            try:
                self.assertEqual("These examples may be harder" in str(view.current_payload()), expected)
            finally:
                await container.preview_tasks.aclose()
                await container.translations.aclose()
