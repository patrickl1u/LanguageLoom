"""Tests for existing-card example Discord controls."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import discord

from anki_builder_app.content.corpora.example_retrieval import CorpusSourceOption
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.edit_examples import (
    DefaultEditExampleProvider,
    EditExampleCandidate,
    EditExamplePicker,
    EditExamplePickerLoad,
    EditExampleSourceResult,
)
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
)
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.workflows import edit_cards
from anki_builder_app.interfaces.discord.workflows.edit_examples import (
    CustomExampleModal,
    EditCurrentExampleModal,
    ExampleLoadingView,
    ExampleSelectMenu,
    ExampleSelectView,
    ExampleSourceOnlyView,
    ExampleSourceSelectMenu,
    send_example_picker,
)
from tests.helpers.discord_callbacks import callback_scope
from tests.helpers.edit_sessions import build_edit_session_services


class _Runtime:
    def __init__(self, picker: EditExamplePicker) -> None:
        self.template = ChineseVocabTemplate()
        self.initial_picker = picker
        self.loaded_candidates: tuple[EditExampleCandidate, ...] = (
            _candidate("loaded"),
        )
        self.load_error: Exception | None = None
        self.load_hook = None

    def card_template_for_state(self, state: NoteEditState):
        return self.template

    def strip_html_for_tts(self, value: str) -> str:
        return value.replace("<b>", "").replace("</b>", "")

    def create_picker(
        self,
        state: NoteEditState,
        source_filter: str = "all",
    ) -> EditExamplePicker:
        return self.initial_picker

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        return (
            CorpusSourceOption("all", "All sources"),
            CorpusSourceOption("general", "General corpora"),
        )

    def source_label(self, source_filter: str) -> str:
        return {"all": "All sources", "general": "General corpora"}.get(
            source_filter,
            source_filter,
        )

    def load_picker_source(
        self,
        state: NoteEditState,
        picker: EditExamplePicker,
        source_filter: str,
    ) -> EditExamplePickerLoad:
        cache_hit = picker.cached_candidates(source_filter) is not None
        if self.load_hook is not None:
            self.load_hook()
        if self.load_error is not None:
            raise self.load_error
        candidates = picker.cached_candidates(source_filter)
        if candidates is None:
            candidates = self.loaded_candidates
        return EditExamplePickerLoad(
            picker.with_source(source_filter, candidates),
            cache_hit=cache_hit,
        )


class _Message:
    def __init__(self) -> None:
        self.edits: list[dict[str, object]] = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)


class _Response:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []
        self.edits: list[dict[str, object]] = []
        self.deferred: list[dict[str, object]] = []

    async def send_message(self, content: str, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def defer(self, **kwargs) -> None:
        self.deferred.append(kwargs)


class _Followup:
    def __init__(
        self,
        *,
        error: Exception | None = None,
        before_send=None,
    ) -> None:
        self.error = error
        self.before_send = before_send
        self.messages: list[dict[str, object]] = []

    async def send(self, content: str, **kwargs) -> None:
        if self.before_send is not None:
            self.before_send()
        if self.error is not None:
            raise self.error
        self.messages.append({"content": content, **kwargs})


class _Interaction:
    def __init__(
        self,
        user_id: int = 123,
        *,
        guild_id: int | None = 456,
        followup_error: Exception | None = None,
        before_followup_send=None,
    ) -> None:
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.message = _Message()
        self.response = _Response()
        self.followup = _Followup(
            error=followup_error,
            before_send=before_followup_send,
        )


class _ViewFactory:
    def __call__(self, session_id, sessions, *, callback_scope, presenter):
        return discord.ui.View()


class EditExampleControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.to_thread = patch(
            "tests.helpers.discord_callbacks.asyncio.to_thread",
            _immediate_to_thread,
        )
        self.to_thread.start()
        self.addCleanup(self.to_thread.stop)

    async def test_learning_source_menu_reaches_real_lookup_without_saving(self) -> None:
        from dataclasses import replace
        from unittest.mock import Mock
        from anki_builder_app.content.corpora.example_retrieval import CorpusExampleSourceRegistry
        from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
        from anki_builder_app.content.learning_corpora.models import LearningSentence, SOURCE_BY_ID
        from anki_builder_app.deck_content.workflows.edit_learning_examples import LearningEditExampleProvider
        from anki_builder_app.deck_content.workflows.editing.learning_examples import LearningEditExampleService
        from tests.helpers.edit_examples import empty_editor_learning_dependencies
        from tests.helpers.learning_corpora import TaggedSentences
        from tests.helpers.language_packs import chinese_language_pack
        from tests.helpers.manual_examples import Corpus, NoExamples, NoModels

        sid, sessions, state = _session()
        state.fields.update(Traditional="學習", Simplified="学习")
        row = LearningSentence("c3", "我学习中文。", "I study Chinese.", "c3:test", "我学习中文。")
        index = LearningCorpusIndex(build_index([row], purpose="research", inputs={}), purpose="research")
        self.addCleanup(index.close)
        dependencies = empty_editor_learning_dependencies(language="chinese")
        dependencies["learning"] = replace(
            dependencies["learning"], index=index,
            tagger=TaggedSentences({row.text: [("我", "PN"), ("学习", "VV"), ("中文", "NN"), ("。", "PU")]}),
        )
        corpus = Corpus()
        pack = chinese_language_pack()
        provider = LearningEditExampleProvider(
            corpus, CorpusExampleSourceRegistry(corpus.source_policies()), NoExamples(),
            fallback_examples=DefaultEditExampleProvider(
                corpus, CorpusExampleSourceRegistry(corpus.source_policies()), NoExamples(),
            ),
            **dependencies,
        )
        repository_sessions = Mock()
        query = EditNoteQueryService(repository_sessions, ChineseVocabTemplate(), pack)
        audio = Mock()
        service = LearningEditExampleService(query, audio, pack, provider, NoModels())
        scope = callback_scope({
            EditNoteQueryService: query, EditSentenceAudioService: audio, EditExampleService: service,
        })
        picker = _picker(all_candidates=(_candidate("partial learning pool", source_filter="c3"),))
        _, current = _picker_sessions(sessions).set(sid, picker)
        menu = ExampleSourceSelectMenu(
            sid, current.revision, _Message(), sessions=sessions,
            picker_sessions=_picker_sessions(sessions), sentence_sessions=_sentence_sessions(sessions),
            callback_scope=scope, presenter=DiscordMessagePresenter(), view_factory=_ViewFactory(),
        )
        options = {option.value: option.label for option in menu.options}
        self.assertEqual(set(SOURCE_BY_ID) & options.keys(), {"c3"})
        self.assertEqual(options["c3"], SOURCE_BY_ID["c3"].label)
        _set_select(menu, "c3")
        interaction = _Interaction()
        await menu.callback(interaction)
        self.assertEqual(interaction.response.edits[0]["content"], "Loading examples from C3 exam passages…")
        candidates = sessions.get(sid).example_picker.picker.candidates
        self.assertEqual([(item.text, item.translation, item.source_filter) for item in candidates],
                         [(row.text, row.translation, "c3")])
        self.assertIn("C3 exam passages", interaction.message.edits[-1]["content"])
        repository_sessions.open.assert_not_called()
        self.assertEqual(audio.mock_calls, [])
        self.assertEqual(state.fields["ExampleFrag"], "<b>old example</b>")

    async def test_edit_cards_does_not_preserve_example_control_names(self) -> None:
        for name in (
            "CustomExampleModal",
            "EditCurrentExampleModal",
            "ExampleLoadingView",
            "ExampleSelectMenu",
            "ExampleSelectView",
            "ExampleSourceOnlyView",
            "ExampleSourceSelectMenu",
            "_example_picker_source_content",
            "_example_picker_view",
            "send_example_picker",
        ):
            self.assertFalse(hasattr(edit_cards, name), name)

    async def test_custom_and_current_modals_validate_and_delegate_metadata(
        self,
    ) -> None:
        session_id, sessions, state = _session(example_source="", example_flag="review")
        runtime = _Runtime(_picker())
        custom = CustomExampleModal(
            session_id,
            _Message(),
            sessions=sessions,
            sentence_sessions=_sentence_sessions(sessions),
            callback_scope=_scope(runtime),
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
        )

        _set_text(custom.sentence_input, " ")
        _set_text(custom.source_input, "manual")
        empty = _Interaction()
        await custom.on_submit(empty)
        self.assertEqual(
            empty.followup.messages[0]["content"], "Example cannot be empty."
        )

        current = EditCurrentExampleModal(
            session_id,
            _Message(),
            sessions=sessions,
            sentence_sessions=_sentence_sessions(sessions),
            callback_scope=_scope(runtime),
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
        )
        self.assertEqual(current.sentence_input.default, "old example")
        _set_text(current.sentence_input, "updated example")
        interaction = _Interaction()
        create_preview = AsyncMock(return_value=None)
        with patch(
            "anki_builder_app.interfaces.discord.workflows.edit_examples."
            "edit_sentence_audio.create_sentence_audio_preview",
            create_preview,
        ):
            await current.on_submit(interaction)
        kwargs = create_preview.await_args.kwargs
        self.assertEqual(kwargs["sentence_text"], "updated example")
        self.assertEqual(kwargs["example_source"], "custom")
        self.assertEqual(kwargs["example_flag"], "review")
        self.assertIs(kwargs["sessions"], sessions)
        self.assertIs(sessions.get(session_id).state, state)

    async def test_missing_session_timeout_is_nonfatal(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime(_picker())
        _, current = _picker_sessions(sessions).set(session_id, runtime.initial_picker)
        view = _source_only_view(session_id, current.revision, sessions, runtime)
        sessions.discard(session_id)
        await view.on_timeout()

    async def test_cached_source_replacement_race_rejects_stale_menu(self) -> None:
        candidate = _candidate("cached")
        picker = _picker(
            all_candidates=(candidate,),
            selected_source="all",
            general_candidates=(candidate,),
        )
        session_id, sessions, _state = _session()
        runtime = _Runtime(picker)
        _, current = _picker_sessions(sessions).set(session_id, picker)
        menu = _source_menu(session_id, current.revision, sessions, runtime)
        _set_select(menu, "general")
        runtime.load_hook = lambda: _picker_sessions(sessions).set(session_id, _picker())

        interaction = _Interaction()
        await menu.callback(interaction)

        self.assertEqual(
            interaction.response.messages[0]["content"],
            "This example picker is no longer current.",
        )

    async def test_fetched_source_replacement_race_rejects_stale_result(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime(_picker())
        _, current = _picker_sessions(sessions).set(session_id, runtime.initial_picker)
        menu = _source_menu(session_id, current.revision, sessions, runtime)
        _set_select(menu, "general")
        runtime.load_hook = lambda: _picker_sessions(sessions).set(session_id, _picker())

        interaction = _Interaction()
        await menu.callback(interaction)

        self.assertEqual(interaction.message.edits, [])
        self.assertTrue(interaction.followup.messages[-1]["ephemeral"])
        self.assertIn("no longer current", interaction.followup.messages[-1]["content"])

    async def test_lookup_failure_does_not_restore_over_newer_picker(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime(_picker())
        _, current = _picker_sessions(sessions).set(session_id, runtime.initial_picker)
        menu = _source_menu(session_id, current.revision, sessions, runtime)
        _set_select(menu, "general")
        runtime.load_error = RuntimeError("lookup failed")
        runtime.load_hook = lambda: _picker_sessions(sessions).set(session_id, _picker())

        interaction = _Interaction()
        await menu.callback(interaction)

        self.assertEqual(interaction.message.edits, [])
        self.assertTrue(interaction.followup.messages[-1]["ephemeral"])
        self.assertIn("no longer current", interaction.followup.messages[-1]["content"])

    async def test_candidate_menu_rejects_invalid_selection(self) -> None:
        picker = _picker(all_candidates=(_candidate("candidate"),))
        session_id, sessions, _state = _session()
        runtime = _Runtime(picker)
        _, current = _picker_sessions(sessions).set(session_id, picker)
        menu = ExampleSelectMenu(
            session_id,
            current.revision,
            _Message(),
            sessions=sessions,
            picker_sessions=_picker_sessions(sessions),
            sentence_sessions=_sentence_sessions(sessions),
            callback_scope=_scope(runtime),
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
        )
        _set_select(menu, "invalid")

        interaction = _Interaction()
        await menu.callback(interaction)

        self.assertEqual(
            interaction.response.messages[0]["content"],
            "This example picker is no longer current.",
        )

    async def test_initial_delivery_failure_clears_only_current_picker(self) -> None:
        session_id, sessions, _state = _session()
        runtime = _Runtime(_picker())
        failed = _Interaction(followup_error=RuntimeError("send failed"))
        with self.assertRaisesRegex(RuntimeError, "send failed"):
            await _send_picker(failed, session_id, sessions, runtime)
        self.assertIsNone(sessions.get(session_id).example_picker)

        replacement = _picker(selected_source="general", general_candidates=())

        def replace_picker() -> None:
            _picker_sessions(sessions).set(session_id, replacement)

        raced = _Interaction(
            followup_error=RuntimeError("raced send failed"),
            before_followup_send=replace_picker,
        )
        with self.assertRaisesRegex(RuntimeError, "raced send failed"):
            await _send_picker(raced, session_id, sessions, runtime)
        current = sessions.get(session_id).example_picker
        self.assertIsNotNone(current)
        self.assertIs(current.picker, replacement)

    async def test_picker_controls_apply_discord_projection_limits(self) -> None:
        long_text = "word " * 30
        candidate = _candidate(long_text, source="source " * 30)
        picker = _picker(all_candidates=(candidate,))
        session_id, sessions, _state = _session()
        runtime = _Runtime(picker)
        runtime.source_options = lambda: (
            CorpusSourceOption("all", "source " * 30),
        )
        _, current = _picker_sessions(sessions).set(session_id, picker)
        view = ExampleSelectView(
            session_id,
            current.revision,
            _Message(),
            sessions=sessions,
            picker_sessions=_picker_sessions(sessions),
            sentence_sessions=_sentence_sessions(sessions),
            callback_scope=_scope(runtime),
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
        )
        source_menu, candidate_menu = (c for c in view.children if isinstance(c, discord.ui.Select))
        self.assertLessEqual(len(source_menu.options[0].label), 100)
        self.assertLessEqual(len(candidate_menu.options[0].label), 100)
        self.assertIsNone(candidate_menu.options[0].description)
        self.assertTrue(candidate_menu.options[0].label.endswith("..."))

        loading = ExampleLoadingView("source " * 30)
        self.assertLessEqual(len(loading.children[0].options[0].label), 100)
        view.stop()
        loading.stop()


def _session(
    *,
    example_source: str = "corpus",
    example_flag: str = "",
) -> tuple[str, EditSessionService, NoteEditState]:
    template = ChineseVocabTemplate()
    state = NoteEditState(
        note_id=1,
        note_key="key",
        revision="test-revision",
        fields={
            "Traditional": "trad",
            "Simplified": "simp",
            "Pinyin": "pin",
            "POS": "Verb",
            "ExampleFrag": "<b>old example</b>",
            "ExampleSource": example_source,
            "ExampleFlag": example_flag,
        },
        template_id=template.template_id,
    )
    sessions = build_edit_session_services(id_factory=lambda: "edit").core
    session_id = sessions.create(state, user_id=123, guild_id=456)
    return session_id, sessions, state


def _candidate(
    text: str,
    *,
    source: str = "corpus",
    source_filter: str = "general",
) -> EditExampleCandidate:
    return EditExampleCandidate(
        text=text,
        translation="translation",
        source=source,
        source_filter=source_filter,
        example_source="corpus",
        example_flag="",
    )


def _picker(
    *,
    all_candidates: tuple[EditExampleCandidate, ...] = (),
    selected_source: str = "all",
    general_candidates: tuple[EditExampleCandidate, ...] | None = None,
) -> EditExamplePicker:
    results = [EditExampleSourceResult("all", all_candidates)]
    if general_candidates is not None:
        results.append(EditExampleSourceResult("general", general_candidates))
    if selected_source == "general" and general_candidates is None:
        results.append(EditExampleSourceResult("general", ()))
    return EditExamplePicker(selected_source, tuple(results))


class BeginnerEditChooserTests(unittest.IsolatedAsyncioTestCase):
    async def test_batch_bilingual_source_pages_preview_and_original_audio_input(self):
        from dataclasses import replace
        from anki_builder_app.study_profiles.models import StudyProfile
        from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import BilingualExampleMenu
        from tests.helpers.example_translations import Translator, service
        from tests.helpers.discord_callbacks import FakeDiscordInteraction
        from tests.helpers.selective_add_views import buttons_by_label, select_by_type

        sid, sessions, _ = _session()
        candidates = tuple(replace(_candidate(str(i)), text=f"學習第{i}句。", translation=f"Corpus {i}") for i in range(7))
        picker = EditExamplePicker("all", (EditExampleSourceResult("all", candidates),))
        runtime = _Runtime(picker)
        scope = _scope(runtime)
        scope.container.dependencies[StudyProfile] = replace(scope.container.get(StudyProfile), example_difficulty="beginner")
        translator = Translator(tuple(f"Generated {i}" for i in range(7)))
        scope.container.dependencies[ExampleTranslations] = service(translator)
        interaction = FakeDiscordInteraction()
        view = await send_example_picker(interaction, session_id=sid, edit_message=_Message(),
            sessions=sessions, picker_sessions=_picker_sessions(sessions), sentence_sessions=_sentence_sessions(sessions),
            callback_scope=scope, presenter=DiscordMessagePresenter(), view_factory=_ViewFactory())
        await view.bilingual.task
        self.assertEqual(translator.calls[0][0], tuple(c.text for c in candidates))
        self.assertEqual(len(select_by_type(view, BilingualExampleMenu).options), 5)
        await buttons_by_label(view)["Next examples"].callback(FakeDiscordInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        self.assertEqual([o.value for o in menu.options], ["5", "6"])
        self.assertEqual(menu.options[1].description, "Generated 6")
        menu._values = ["6"]
        preview = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.edit_examples.edit_sentence_audio.create_candidate_sentence_audio_preview", new_callable=AsyncMock) as audio:
            await menu.callback(preview)
            audio.assert_not_awaited()
            self.assertIn("Generated 6", str(preview.response.edits[-1]["embeds"][0].to_dict()))
            use = buttons_by_label(view)["Use this example"]
            await use.callback(FakeDiscordInteraction())
            self.assertIs(audio.await_args.kwargs["candidate"], candidates[6])
            duplicate = FakeDiscordInteraction()
            await use.callback(duplicate)
            self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
            self.assertEqual(audio.await_count, 1)

    async def test_source_changes_clear_old_embeds_and_preserve_failure_notices(self):
        from dataclasses import replace
        from anki_builder_app.study_profiles.models import StudyProfile
        from tests.helpers.discord_callbacks import FakeDiscordInteraction
        from tests.helpers.selective_add_views import select_by_type
        from anki_builder_app.interfaces.discord.presentation import send_discord_payload, DiscordMessagePayload

        for failed in (False, True):
            with self.subTest(failed=failed):
                sid, sessions, _ = _session()
                picker = _picker(
                    all_candidates=(_candidate("original"),), general_candidates=()
                )
                runtime = _Runtime(picker)
                scope = _scope(runtime)
                scope.container.dependencies[StudyProfile] = replace(
                    scope.container.get(StudyProfile), example_difficulty="beginner"
                )
                _, record = _picker_sessions(sessions).set(sid, picker)
                view = ExampleSelectView(
                    sid,
                    record.revision,
                    _Message(),
                    sessions=sessions,
                    picker_sessions=_picker_sessions(sessions),
                    sentence_sessions=_sentence_sessions(sessions),
                    callback_scope=scope,
                    presenter=DiscordMessagePresenter(),
                    view_factory=_ViewFactory(),
                )
                message = await send_discord_payload(
                    FakeDiscordInteraction().followup.send,
                    DiscordMessagePayload(),
                    view=view,
                )
                await view.bilingual.task
                self.assertTrue(message.payload["embeds"])
                if failed:
                    runtime.load_error = RuntimeError("source unavailable")
                interaction = FakeDiscordInteraction(message=message)
                # The message fake models Discord PATCH: omitted embeds remain.
                interaction.response.edit_message = message.edit
                menu = select_by_type(view, ExampleSourceSelectMenu)
                menu._values = ["llm" if failed else "general"]
                self.assertTrue(await view.interaction_check(interaction))
                await menu.callback(interaction)
                if failed:
                    self.assertIn("Examples could not be loaded", message.payload["content"])
                    self.assertTrue(message.payload["embeds"])
                    self.assertEqual(message.edits[-2]["embeds"], [])
                else:
                    self.assertIn("No examples found", message.payload["content"])
                    self.assertEqual(message.payload["embeds"], [])
                    # Returning to a populated source restores its matching embed.
                    menu = select_by_type(
                        message.payload["view"], ExampleSourceSelectMenu
                    )
                    menu._values = ["all"]
                    await menu.callback(interaction)
                    self.assertTrue(message.payload["embeds"])
                    self.assertIn(
                        "original", str(message.payload["embeds"][0].to_dict())
                    )

    async def test_replaced_source_and_intruder_cannot_confirm_old_preview(self):
        from dataclasses import replace
        from anki_builder_app.study_profiles.models import StudyProfile
        from tests.helpers.discord_callbacks import FakeDiscordInteraction
        from tests.helpers.selective_add_views import buttons_by_label, select_by_type
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import (
            BilingualExampleMenu,
        )

        sid, sessions, _ = _session()
        runtime = _Runtime(_picker(all_candidates=(_candidate("original"),)))
        scope = _scope(runtime)
        scope.container.dependencies[StudyProfile] = replace(
            scope.container.get(StudyProfile), example_difficulty="beginner"
        )
        _, current = _picker_sessions(sessions).set(sid, runtime.initial_picker)
        view = ExampleSelectView(
            sid,
            current.revision,
            _Message(),
            sessions=sessions,
            picker_sessions=_picker_sessions(sessions),
            sentence_sessions=_sentence_sessions(sessions),
            callback_scope=scope,
            presenter=DiscordMessagePresenter(),
            view_factory=_ViewFactory(),
        )
        menu = select_by_type(view, BilingualExampleMenu)
        menu._values = ["0"]
        intruder = FakeDiscordInteraction(user_id=999)
        await menu.callback(intruder)
        self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
        await menu.callback(FakeDiscordInteraction())
        self.assertFalse(buttons_by_label(view)["Use this example"].disabled)
        _picker_sessions(sessions).replace(
            sid, current.revision, runtime.initial_picker
        )
        stale = FakeDiscordInteraction()
        await buttons_by_label(view)["Use this example"].callback(stale)
        self.assertTrue(stale.response.sent_messages[-1]["ephemeral"])


def _source_menu(session_id, revision, sessions, runtime) -> ExampleSourceSelectMenu:
    return ExampleSourceSelectMenu(
        session_id,
        revision,
        _Message(),
        sessions=sessions,
        picker_sessions=_picker_sessions(sessions),
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=_ViewFactory(),
    )


def _source_only_view(session_id, revision, sessions, runtime) -> ExampleSourceOnlyView:
    return ExampleSourceOnlyView(
        session_id,
        revision,
        _Message(),
        sessions=sessions,
        picker_sessions=_picker_sessions(sessions),
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=_ViewFactory(),
    )


async def _send_picker(interaction, session_id, sessions, runtime):
    return await send_example_picker(
        interaction,
        session_id=session_id,
        edit_message=_Message(),
        sessions=sessions,
        picker_sessions=_picker_sessions(sessions),
        sentence_sessions=_sentence_sessions(sessions),
        callback_scope=_scope(runtime),
        presenter=DiscordMessagePresenter(),
        view_factory=_ViewFactory(),
    )


def _picker_sessions(
    sessions: EditSessionService,
) -> ExamplePickerSessionService:
    return ExamplePickerSessionService(sessions.store)


def _sentence_sessions(
    sessions: EditSessionService,
) -> SentenceAudioSessionService:
    return SentenceAudioSessionService(sessions.store)


def _scope(runtime: _Runtime):
    return callback_scope(
        {
            EditNoteQueryService: runtime,
            EditSentenceAudioService: runtime,
            EditExampleService: runtime,
        }
    )


def _set_select(select: discord.ui.Select, value: str) -> None:
    select._values = [value]


def _set_text(text_input: discord.ui.TextInput, value: str) -> None:
    text_input._value = value


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


if __name__ == "__main__":
    unittest.main()


class ChineseEditAiChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_button_with_corpus_reuses_source_cache_and_retains_corpus(self):
        from dataclasses import replace
        from anki_builder_app.study_profiles.models import StudyProfile
        from tests.helpers.discord_callbacks import FakeDiscordInteraction
        from tests.helpers.selective_add_views import buttons_by_label
        for difficulty in ("beginner", "advanced"):
            sid, sessions, _ = _session()
            picker = _picker()
            runtime = _Runtime(picker)
            runtime.loaded_candidates = (replace(_candidate("我想买一本书。"), source="AI generated", source_filter="llm"),)
            scope = _scope(runtime)
            scope.container.dependencies[StudyProfile] = replace(scope.container.get(StudyProfile), example_difficulty=difficulty)
            click = FakeDiscordInteraction()
            view = await send_example_picker(click, session_id=sid, edit_message=_Message(), sessions=sessions,
                picker_sessions=_picker_sessions(sessions), sentence_sessions=_sentence_sessions(sessions), callback_scope=scope,
                presenter=DiscordMessagePresenter(), view_factory=_ViewFactory())
            generate = FakeDiscordInteraction()
            await buttons_by_label(view)["Generate AI examples"].callback(generate)
            self.assertIn("Generating examples", generate.response.edits[-1]["content"])
            current = generate.message.edits[-1]["view"]
            self.assertEqual(current.picker.selected_source, "llm")
            self.assertEqual(current.picker.cached_candidates("all"), picker.candidates)
            back = FakeDiscordInteraction()
            await buttons_by_label(current)["Back to corpus examples"].callback(back)
            self.assertEqual(back.response.edits[-1]["view"].picker.candidates, picker.candidates)
