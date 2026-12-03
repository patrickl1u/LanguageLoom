"""Focused tests for split-rebuild example finalization."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from functools import partial
from unittest.mock import patch

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
)
import anki_builder_app.interfaces.discord.workflows.rebuild_split.examples as subject
from anki_builder_app.interfaces.discord.workflows.rebuild_split.examples import (
    RebuildSplitExampleSelectionView,
    send_rebuild_split_example_selection,
)
from anki_builder_app.interfaces.discord.presentation.budget import (
    MAX_CONTENT_LENGTH,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from tests.helpers.edit_card_views import FakeRebuildSplitRuntime, _immediate_to_thread, _item_with_label, _rebuild_split_navigator, _sample_state, _store_rebuild_session


def _candidate(option_id: str) -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        option_id=f"{option_id}:candidate",
        text="example",
        translation="",
        source_label="Corpus",
        source_filter="general",
        example_source="corpus",
        example_flag="GEN",
    )


class RebuildSplitExampleFinalizationTests(unittest.IsolatedAsyncioTestCase):
    """A manual rebuild write owns its captured selection until completion."""

    def _view(self, temp_dir: str):
        runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
        candidate = _candidate("b0:s1")
        session_id, sessions = _store_rebuild_session(
            _sample_state(),
            preview=runtime.split_preview,
            schedule_summary=runtime.schedule_summary,
            selected_option_ids=("b0:s1",),
            examples_by_option={"b0:s1": (candidate,)},
            selected_examples={"b0:s1": candidate},
            preserve_option_id="b0:s1",
        )
        view = _rebuild_split_navigator(
            session_id,
            sessions,
            runtime,
        ).example_selection_view()
        return runtime, session_id, sessions, view

    async def test_generation_shows_progress_and_rejects_overlapping_requests(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import HeldExecutor
        with TemporaryDirectory() as temp_dir:
            runtime, sid, sessions, view = self._view(temp_dir)
            held = HeldExecutor()
            get = view.callback_scope.container.get
            view.callback_scope.container.get = lambda dependency: held if dependency is ProviderExecutor else get(dependency)
            click = FakeDiscordInteraction()
            with patch.object(type(view.selective_sense), "generate_split_llm_examples", return_value=()):
                work = asyncio.create_task(view.generate_llm_examples.callback(click))
                try:
                    await held.started.wait()
                    self.assertIn("Generating examples", click.response.edits[-1]["content"])
                    duplicate = FakeDiscordInteraction()
                    await view.generate_llm_examples.callback(duplicate)
                    self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
                    self.assertEqual(len(held.users), 1)
                finally:
                    held.release.set()
                    await work
            self.assertFalse(sessions.get(sid).rebuild_refreshing)
            self.assertIn("No examples", click.followup.sent[-1]["content"])

    async def test_display_failure_does_not_claim_or_write_and_retry_succeeds(self):
        from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
            DiscordEditCallbackScope,
        )

        with TemporaryDirectory() as temp_dir:
            runtime, session_id, sessions, view = self._view(temp_dir)
            with patch.object(
                DiscordEditCallbackScope,
                "display",
                side_effect=RuntimeError("settings unavailable"),
            ):
                await partial(view.save_selection, button=view.finalize)(
                    FakeDiscordInteraction()
                )
            self.assertFalse(sessions.get(session_id).rebuild_saving)
            self.assertEqual(runtime.migrate_calls, [])
            with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
                await partial(view.save_selection, button=view.finalize)(
                    FakeDiscordInteraction()
                )
            self.assertEqual(len(runtime.migrate_calls), 1)
            self.assertFalse(sessions.get(session_id).rebuild_saving)

    async def test_claim_blocks_cancel_navigation_and_second_finalize(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime, session_id, sessions, view = self._view(temp_dir)
            started = asyncio.Event()
            release = asyncio.Event()

            async def blocked_to_thread(function, /, *args, **kwargs):
                if getattr(function, "__name__", "") == (
                    "migrate_unsplit_rebuild_selection"
                ):
                    started.set()
                    await release.wait()
                return function(*args, **kwargs)

            first = FakeDiscordInteraction()
            second = FakeDiscordInteraction()
            canceled = FakeDiscordInteraction()
            navigated = FakeDiscordInteraction()
            with patch.object(subject.asyncio, "to_thread", blocked_to_thread):
                write = asyncio.create_task(
                    partial(view.save_selection, button=view.finalize)(first)
                )
                await started.wait()

                self.assertTrue(sessions.get(session_id).rebuild_saving)
                await _item_with_label(view, "Cancel").callback(canceled)
                await _item_with_label(view, "Previous").callback(navigated)
                await partial(view.save_selection, button=view.finalize)(second)

                for interaction in (canceled, navigated, second):
                    self.assertIn(
                        "in progress",
                        interaction.response.sent_messages[-1]["content"],
                    )
                release.set()
                await write

            current = sessions.get(session_id)
            self.assertIsNone(current.rebuild)
            self.assertFalse(current.rebuild_saving)
            self.assertIsNone(first.message.edits[-1]["view"])
            self.assertEqual(len(runtime.migrate_calls), 1)

    async def test_precommit_failure_releases_claim_and_restores_controls(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime, session_id, sessions, view = self._view(temp_dir)
            interaction = FakeDiscordInteraction()

            with (
                patch.object(
                    runtime,
                    "migrate_unsplit_rebuild_selection",
                    side_effect=RuntimeError("migration failed"),
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                await partial(view.save_selection, button=view.finalize)(interaction)

            current = sessions.get(session_id)
            self.assertIsNotNone(current.rebuild)
            self.assertFalse(current.rebuild_saving)
            self.assertIsInstance(
                interaction.message.edits[-1]["view"],
                RebuildSplitExampleSelectionView,
            )
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "Split rebuild failed: migration failed",
            )

    async def test_lookup_failure_restores_visible_auto_split_reason(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            preview = runtime.split_preview
            runtime.split_preview = replace(
                preview,
                language_pack_id="chinese",
                card_template_id="template",
                options=(
                    *preview.options,
                    replace(
                        preview.options[0],
                        option_id="b0:s3",
                        sense_index=3,
                        definition="to emphasize practical results",
                        note_key=f"{preview.options[0].base_note_key}\u241fs3",
                    ),
                    replace(
                        preview.options[0],
                        option_id="b0:s4",
                        sense_index=4,
                        definition="realistic in approach",
                        note_key=f"{preview.options[0].base_note_key}\u241fs4",
                    ),
                ),
            )
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
                preserve_option_id="b0:s1",
            )
            navigator = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
            )
            release = replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True)
            exposure = AutoSplitExposurePolicy(
                SenseAutoSplitConfig(
                    True,
                    frozenset({123}),
                    "http://ollama",
                    Path("/hanlp"),
                    exposure_mode=AutoSplitExposureMode.ALLOWLIST,
                ),
                release,
            )
            original_get = navigator.callback_scope.container.get

            def exposed_get(dependency: type) -> object:
                if dependency is AutoSplitExposurePolicy:
                    return exposure
                return original_get(dependency)

            interaction = FakeDiscordInteraction()
            with (
                patch.object(
                    navigator.callback_scope.container,
                    "get",
                    side_effect=exposed_get,
                ),
                patch.object(
                    runtime,
                    "fetch_split_examples",
                    side_effect=RuntimeError("offline"),
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                await send_rebuild_split_example_selection(
                    interaction,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=navigator.rebuild_sessions,
                    preserve_option_id="b0:s1",
                    callback_scope=navigator.callback_scope,
                    navigator=navigator,
                )

            restored = interaction.message.edits[-1]
            restored_view = restored["view"]
            self.assertEqual(len(restored_view.preview.options), 4)
            self.assertTrue(restored_view.auto_split_exposure.visible)
            self.assertFalse(restored_view.auto_split_exposure.enabled)
            self.assertIn("Examples could not be loaded. Please try Continue again.", restored["content"])
            self.assertIn(
                "at most 3 visible senses; this preview has 4",
                restored["content"],
            )
            button = _item_with_label(restored_view, "Review Auto-Split")
            self.assertTrue(button.disabled)

    async def test_lookup_failure_preserves_selected_senses_within_budget(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            preview = runtime.split_preview
            first = preview.options[0]
            options = tuple(
                replace(
                    first,
                    option_id=f"b0:s{index}",
                    sense_index=index,
                    definition=f"meaning {index} " + "definition " * 20,
                    note_key=f"{first.base_note_key}\u241fs{index}",
                )
                for index in range(1, 10)
            )
            runtime.split_preview = replace(preview, options=options)
            selected_option_ids = tuple(
                option.option_id for option in options
            )
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=selected_option_ids,
                preserve_option_id=options[0].option_id,
            )
            navigator = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
            )
            interaction = FakeDiscordInteraction()

            with (
                patch.object(
                    runtime,
                    "fetch_split_examples",
                    side_effect=RuntimeError("unavailable " * 200),
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                await send_rebuild_split_example_selection(
                    interaction,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=navigator.rebuild_sessions,
                    preserve_option_id=options[0].option_id,
                    callback_scope=navigator.callback_scope,
                    navigator=navigator,
                )

            restored = interaction.message.edits[-1]["content"]
            self.assertLessEqual(len(restored), MAX_CONTENT_LENGTH)
            self.assertTrue(restored.startswith("Examples could not be loaded."))
            self.assertIn("**Selected Senses**", restored)
            self.assertIn(f"{first.pos_label} sense 1: meaning 1", restored)
            self.assertIn(f"{first.pos_label} sense 8: meaning 8", restored)
            self.assertIn("… and 1 more", restored)


if __name__ == "__main__":
    unittest.main()


class BeginnerRebuildChooserTests(unittest.IsolatedAsyncioTestCase):
    async def test_bilingual_pages_preview_then_confirm_original_rebuild_candidate(self):
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import BilingualExampleMenu
        from tests.helpers.selective_add_views import select_by_type, buttons_by_label
        with TemporaryDirectory() as directory:
            runtime = FakeRebuildSplitRuntime(Path(directory) / 'media')
            preview = replace(runtime.split_preview, language_pack_id='chinese', example_difficulty='beginner')
            candidates = tuple(replace(_candidate('b0:s1'), option_id=f'b0:s1:{i}', text=f'學習第{i}句。', translation=f'Corpus {i}') for i in range(7))
            sid, sessions = _store_rebuild_session(_sample_state(), preview=preview,
                schedule_summary=runtime.schedule_summary, selected_option_ids=('b0:s1',),
                examples_by_option={'b0:s1': candidates}, selected_examples={}, preserve_option_id='b0:s1')
            sessions.get(sid).example_translations.english.update((c.text, f'Generated {i}') for i, c in enumerate(candidates))
            navigator = _rebuild_split_navigator(sid, sessions, runtime)
            view = navigator.example_selection_view()
            menu = select_by_type(view, BilingualExampleMenu)
            self.assertEqual(len(menu.options), 5)
            self.assertEqual(menu.options[0].description, 'Generated 0')
            await buttons_by_label(view)['Next examples'].callback(FakeDiscordInteraction())
            menu = select_by_type(view, BilingualExampleMenu)
            menu._values = [candidates[6].option_id]
            interaction = FakeDiscordInteraction()
            await menu.callback(interaction)
            self.assertIn('Generated 6', str(interaction.response.edits[-1]['embeds'][0].to_dict()))
            self.assertEqual(sessions.get(sid).rebuild.selection.selected_examples, {})
            use = buttons_by_label(view)['Use this example']
            confirmed = FakeDiscordInteraction()
            await use.callback(confirmed)
            current = confirmed.response.edits[-1]["view"]
            self.assertFalse(current.finalize.disabled)
            self.assertIn("Selected: example 7", current.current_payload().embeds[0].footer)
            await buttons_by_label(current)["Next examples"].callback(FakeDiscordInteraction())
            menu = select_by_type(current, BilingualExampleMenu)
            self.assertEqual([o.value for o in menu.options if o.default], [candidates[6].option_id])
            self.assertIn("Selected", current.current_payload().embeds[0].fields[1].name)
            selected = sessions.get(sid).rebuild.selection
            self.assertEqual(selected.selected_examples['b0:s1'], candidates[6])
            self.assertEqual(selected.preserve_option_id, 'b0:s1')
            stale = FakeDiscordInteraction()
            await use.callback(stale)
            self.assertTrue(stale.response.sent_messages[-1]['ephemeral'])


class ChineseRebuildAiChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_rebuild_renders_new_ai_choices_and_retains_confirmed_corpus(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import ResultExecutor
        from tests.helpers.discord_callbacks import FakeDiscordMessage
        from tests.helpers.selective_add_views import buttons_by_label
        for difficulty in ("beginner", "advanced"):
            with TemporaryDirectory() as directory:
                runtime = FakeRebuildSplitRuntime(Path(directory) / "media")
                runtime.split_preview = replace(runtime.split_preview, language_pack_id="chinese", example_difficulty=difficulty)
                corpus = replace(_candidate("b0:s1"), text="他做事很务实。")
                ai = replace(corpus, option_id="ai", text="我们需要务实的办法。", source_label="AI generated")
                sid, sessions = _store_rebuild_session(_sample_state(), preview=runtime.split_preview, schedule_summary=runtime.schedule_summary,
                    selected_option_ids=("b0:s1",), examples_by_option={"b0:s1": (corpus,)}, selected_examples={"b0:s1": corpus}, preserve_option_id="b0:s1")
                view = _rebuild_split_navigator(sid, sessions, runtime).example_selection_view()
                generator = ResultExecutor((ai,))
                container = view.callback_scope.container
                get = container.get
                container.get = lambda dependency, get=get, generator=generator: generator if dependency is ProviderExecutor else get(dependency)
                click = FakeDiscordInteraction()
                click.message = FakeDiscordMessage()
                self.assertFalse(view.generate_llm_examples.disabled)
                await view.generate_llm_examples.callback(click)
                current = click.message.edits[-1]["view"]
                self.assertIn(ai.text, str(click.message.edits[-1]["embeds"][0].to_dict()))
                self.assertEqual(sessions.get(sid).rebuild.selection.selected_examples["b0:s1"], corpus)
                back = FakeDiscordInteraction()
                await buttons_by_label(current)["Back to corpus examples"].callback(back)
                self.assertEqual(back.response.edits[-1]["view"].bilingual.choices[0].text, corpus.text)
                self.assertEqual(runtime.migrate_calls, [])
