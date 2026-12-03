"""Direct tests for Discord existing-card rebuild controls."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import asyncio
from functools import partial
from unittest.mock import AsyncMock, patch

from anki_builder_app.content.dictionaries.entries import (
    mandarin_pronunciation_option,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    GeneratedNoteCandidate,
    UpsertSummary,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    no_change_mutation,
)
from anki_builder_app.deck_content.templates import ChineseVocabTemplate
from anki_builder_app.deck_content.workflows.rebuild import RebuildPreview
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    RebuildPreviewSaveInProgressError,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.workflows import rebuild_cards as subject
import anki_builder_app.interfaces.discord.workflows.rebuild_split.examples as split_subject
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.rebuild_cards import (
    RebuildConfirmView,
    RebuildSplitPromptView,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.examples import (
    RebuildExampleSelectionMenu,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.modals import (
    RebuildCustomDefinitionModal,
    RebuildCustomExampleModal,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation import (
    DefaultRebuildSplitNavigator,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.pronunciation import (
    RebuildSensePronunciationMenu,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.schedule import (
    RebuildScheduleSelectMenu,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection import (
    RebuildSenseSelectionMenu,
    RebuildSplitSenseSelectionView,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction, FakeDiscordMessage
from tests.helpers.edit_card_views import FakeRebuildSplitRuntime, FakeUiRuntime, TRAD_WUSHI, _immediate_to_thread, _item_with_label, _sample_state, _split_preview, _runtime_provider, _store_edit_session, _store_rebuild_session, _text_input_set_value

from tests.helpers.rebuild_split_views import (
    _candidate,
    _navigator,
)


def _preview() -> RebuildPreview:
    return RebuildPreview(
        field_updates=(("Traditional", TRAD_WUSHI),),
        word_audio_path=None,
        sentence_audio_path=None,
        original_word_audio_field="",
        original_sentence_audio_field="",
        alt_form_patches=(),
    )


class RebuildCardsControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_controls_enforce_owner_and_propagate_dependencies(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
            )
            presenter = DiscordMessagePresenter()
            edit_message = FakeDiscordMessage()
            view = RebuildSplitPromptView(
                session_id,
                edit_message,
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=_runtime_provider(runtime, sessions),
                presenter=presenter,
                view_factory=EditCardView,
            )

            for label in ("Split by meaning", "Keep meanings together", "Cancel"):
                interaction = FakeDiscordInteraction(user_id=999)
                await _item_with_label(view, label).callback(interaction)
                self.assertEqual(
                    interaction.response.sent_messages[-1]["content"],
                    "Not your session.",
                )

            choose_interaction = FakeDiscordInteraction()
            await _item_with_label(view, "Split by meaning").callback(choose_interaction)
            next_view = choose_interaction.response.edits[-1]["view"]
            self.assertIsInstance(next_view, RebuildSplitSenseSelectionView)
            self.assertIs(next_view.navigator.view_factory, EditCardView)
            next_view.stop()

            rebuild_interaction = FakeDiscordInteraction()
            with patch.object(
                subject, "send_rebuild_preview", new_callable=AsyncMock
            ) as send:
                await _item_with_label(view, "Keep meanings together").callback(
                    rebuild_interaction
                )
            self.assertFalse(send.await_args.kwargs["allow_split_prompt"])
            self.assertIs(send.await_args.kwargs["view_factory"], EditCardView)

            cancel_interaction = FakeDiscordInteraction()
            await _item_with_label(view, "Cancel").callback(cancel_interaction)
            self.assertIsNone(sessions.get(session_id).rebuild)
            view.stop()

    async def test_unsplit_prompt_keeps_claim_and_terminal_feedback_after_cancellation(self):
        from tests.helpers.example_translations import HeldExecutor
        from anki_builder_app.concurrency.execution import ProviderExecutor
        with TemporaryDirectory() as directory:
            runtime = FakeRebuildSplitRuntime(Path(directory) / "media")
            session_id, sessions = _store_rebuild_session(
                _sample_state(), preview=_split_preview(),
                schedule_summary=CardScheduleSummary(1, (1,), False),
                selected_option_ids=("b0:s1",),
            )
            scope = _runtime_provider(runtime, sessions)
            executor = HeldExecutor()
            default_get = scope.container.get
            scope.container.get = lambda dependency: executor if dependency is ProviderExecutor else default_get(dependency)
            view = RebuildSplitPromptView(session_id, FakeDiscordMessage(), sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store), callback_scope=scope,
                presenter=DiscordMessagePresenter(), view_factory=EditCardView)
            interaction = FakeDiscordInteraction()
            pending = asyncio.create_task(_item_with_label(view, "Keep meanings together").callback(interaction))
            try:
                await executor.started.wait()
                self.assertEqual(interaction.response.edits[0]["view"].children[0].label, "Preparing card preview…")
                cancel = FakeDiscordInteraction()
                await _item_with_label(view, "Cancel").callback(cancel)
                self.assertTrue(cancel.response.sent_messages[0]["ephemeral"])
                pending.cancel()
            finally:
                executor.release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            self.assertIsNone(sessions.get(session_id).rebuild_generation)
            self.assertTrue(view.is_finished())
            self.assertIsNone(interaction.message.edits[-1]["view"])
            self.assertIn("Card preview ready", interaction.message.edits[-1]["content"])
            interaction.followup.sent[-1]["view"].stop()

    async def test_sense_and_schedule_controls_cover_paging_selection_and_cancel(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1", "b0:s2"),
            )
            navigator = _navigator(session_id, sessions, runtime)
            view = navigator.sense_selection_view()

            wrong = FakeDiscordInteraction(user_id=999)
            self.assertFalse(await view.interaction_check(wrong))
            self.assertTrue(await view.interaction_check(FakeDiscordInteraction()))
            self.assertEqual(len(view.page_options()), 2)

            refresh = FakeDiscordInteraction()
            await view.refresh(refresh, content="refreshed")
            refresh.response.edits[-1]["view"].stop()
            for label in ("Previous", "Next"):
                interaction = FakeDiscordInteraction()
                await _item_with_label(view, label).callback(interaction)
                interaction.response.edits[-1]["view"].stop()

            menu = next(
                item
                for item in view.children
                if isinstance(item, RebuildSenseSelectionMenu)
            )
            menu._values = ["b0:s2"]
            selected = FakeDiscordInteraction()
            await menu.callback(selected)
            self.assertEqual(
                RebuildSessionService(sessions.store)
                .get_selection(session_id)
                .selection.selected_option_ids,
                ("b0:s2",),
            )
            selected.response.edits[-1]["view"].stop()

            schedule_view = navigator.schedule_selection_view()
            wrong = FakeDiscordInteraction(user_id=999)
            self.assertFalse(await schedule_view.interaction_check(wrong))
            self.assertTrue(
                await schedule_view.interaction_check(FakeDiscordInteraction())
            )
            schedule_menu = next(
                item
                for item in schedule_view.children
                if isinstance(item, RebuildScheduleSelectMenu)
            )
            schedule_menu._values = ["b0:s2"]
            with patch.object(
                DefaultRebuildSplitNavigator,
                "select_schedule_owner",
                new_callable=AsyncMock,
            ) as send_examples:
                await schedule_menu.callback(FakeDiscordInteraction())
            self.assertEqual(
                send_examples.await_args.kwargs["preserve_option_id"],
                "b0:s2",
            )
            schedule_source = sessions.get(session_id)
            self.assertEqual(
                send_examples.await_args.kwargs["expected_selection_revision"],
                schedule_source.rebuild_selection_revision,
            )
            self.assertEqual(
                send_examples.await_args.kwargs["expected_review_revision"],
                schedule_source.auto_split_review_revision,
            )

            canceled = FakeDiscordInteraction()
            await _item_with_label(view, "Cancel").callback(canceled)
            self.assertIsNone(sessions.get(session_id).rebuild)
            view.stop()
            schedule_view.stop()

    async def test_example_lookup_failure_restores_sense_selection(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
            )
            interaction = FakeDiscordInteraction()

            with (
                patch.object(
                    runtime,
                    "fetch_split_examples",
                    side_effect=RuntimeError("lookup failed"),
                ),
                patch.object(split_subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                await _navigator(
                    session_id,
                    sessions,
                    runtime,
                ).load_examples(
                    interaction,
                    preserve_option_id="b0:s1",
                )

            self.assertEqual(
                interaction.message.edits[-1]["content"],
                "Examples could not be loaded. Please try Continue again.\n\n"
                "**Selected Senses**\n"
                "Verb sense 1: practical; pragmatic",
            )
            interaction.message.edits[-1]["view"].stop()

    def test_current_example_projection_handles_empty_duplicate_and_new_values(
        self,
    ) -> None:
        card_template = ChineseVocabTemplate()

        empty = _sample_state(example="")
        self.assertIsNone(
            split_subject.current_example_candidate(empty, card_template, "b0:s1")
        )
        examples = {"b0:s1": (_candidate("b0:s1", "old example"),)}
        state = _sample_state(example="<b>old example</b>")
        self.assertIs(
            split_subject.with_current_example_for_preserved_sense(
                examples,
                state,
                card_template,
                "b0:s1",
            ),
            examples,
        )
        projected = split_subject.with_current_example_for_preserved_sense(
            {},
            state,
            card_template,
            "b0:s1",
        )
        self.assertEqual(projected["b0:s1"][0].text, "old example")

    async def test_example_navigation_skip_and_modal_buttons(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            examples = {
                "b0:s1": (_candidate("b0:s1", "one"),),
                "b0:s2": (_candidate("b0:s2", "two"),),
            }
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1", "b0:s2"),
                examples_by_option=examples,
                selected_examples={"b0:s1": examples["b0:s1"][0]},
                preserve_option_id="b0:s1",
                index=1,
            )
            view = _navigator(
                session_id,
                sessions,
                runtime,
            ).example_selection_view()

            wrong = FakeDiscordInteraction(user_id=999)
            self.assertFalse(await view.interaction_check(wrong))
            self.assertTrue(await view.interaction_check(FakeDiscordInteraction()))

            previous = FakeDiscordInteraction()
            await _item_with_label(view, "Previous").callback(previous)
            previous.response.edits[-1]["view"].stop()
            following = FakeDiscordInteraction()
            await _item_with_label(view, "Next").callback(following)
            following.response.edits[-1]["view"].stop()

            skipped = FakeDiscordInteraction()
            await _item_with_label(view, "Skip This Sense").callback(skipped)
            skipped.response.edits[-1]["view"].stop()
            denied = FakeDiscordInteraction()
            await _item_with_label(view, "Skip This Sense").callback(denied)
            self.assertIn("Cannot skip", denied.response.sent_messages[-1]["content"])

            custom_example = FakeDiscordInteraction()
            await _item_with_label(view, "Custom Example").callback(custom_example)
            self.assertIsInstance(
                custom_example.response.modals[-1], RebuildCustomExampleModal
            )
            custom_definition = FakeDiscordInteraction()
            await _item_with_label(view, "Custom Definition").callback(
                custom_definition
            )
            self.assertIsInstance(
                custom_definition.response.modals[-1],
                RebuildCustomDefinitionModal,
            )

            empty_session_id, empty_sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s2",),
                examples_by_option={"b0:s2": examples["b0:s2"]},
                preserve_option_id="",
            )
            empty_view = _navigator(
                empty_session_id,
                empty_sessions,
                runtime,
            ).example_selection_view()
            emptied = FakeDiscordInteraction()
            await _item_with_label(empty_view, "Skip This Sense").callback(emptied)
            self.assertEqual(
                emptied.response.edits[-1]["content"], "No senses selected."
            )
            view.stop()
            empty_view.stop()

    async def test_llm_generation_handles_error_empty_and_candidates(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")

            async def run_generation(result: object) -> FakeDiscordInteraction:
                session_id, sessions = _store_rebuild_session(
                    _sample_state(),
                    preview=runtime.split_preview,
                    schedule_summary=runtime.schedule_summary,
                    selected_option_ids=("b0:s1",),
                    examples_by_option={"b0:s1": ()},
                    preserve_option_id="b0:s1",
                )
                view = _navigator(
                    session_id,
                    sessions,
                    runtime,
                ).example_selection_view()
                interaction = FakeDiscordInteraction()
                side_effect = result if isinstance(result, Exception) else None
                return_value = () if isinstance(result, Exception) else result
                with (
                    patch.object(
                        runtime,
                        "generate_split_llm_examples",
                        side_effect=side_effect,
                        return_value=return_value,
                    ),
                    patch.object(
                        split_subject.asyncio, "to_thread", _immediate_to_thread
                    ),
                ):
                    await _item_with_label(view, "Generate examples").callback(
                        interaction
                    )
                view.stop()
                return interaction

            failed = await run_generation(RuntimeError("llm failed"))
            self.assertEqual(
                failed.followup.sent[-1]["content"],
                "Examples could not be generated. Try again or write a sentence.",
            )
            empty = await run_generation(())
            self.assertEqual(
                empty.followup.sent[-1]["content"],
                "No examples were generated. Choose another source or write a sentence.",
            )
            generated = await run_generation((_candidate("b0:s1", "generated"),))
            self.assertTrue(generated.message.edits)

    async def test_multi_reading_selection_reaches_rebuild_migration(self) -> None:
        with TemporaryDirectory() as temp_dir:
            preview = _split_preview()
            putonghua = mandarin_pronunciation_option(
                "pi\u00e1nyi",
                ("putonghua", "standard"),
            )
            guoyu = mandarin_pronunciation_option(
                "pi\u00e1ny\u00ed",
                ("guoyu", "standard"),
            )
            first = preview.options[0]
            base_key = first.base_note_key.replace(
                first.pronunciation,
                putonghua.value,
            )
            preview = replace(
                preview,
                pronunciation_label="Kana",
                options=(
                    replace(
                        first,
                        pronunciation=putonghua.value,
                        pronunciation_options=(putonghua, guoyu),
                        base_note_key=base_key,
                        note_key=base_key + "\u241fs1",
                    ),
                    preview.options[1],
                ),
            )
            runtime = FakeRebuildSplitRuntime(
                Path(temp_dir) / "media",
                preview=preview,
            )
            state = _sample_state(note_key=base_key)
            selected = {"b0:s1": _candidate("b0:s1", "sense one example")}
            session_id, sessions = _store_rebuild_session(
                state,
                preview=preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
                examples_by_option={"b0:s1": (selected["b0:s1"],)},
                selected_examples=selected,
                pronunciation_selections={"b0:s1": guoyu.value},
                preserve_option_id="b0:s1",
            )
            view = _navigator(
                session_id,
                sessions,
                runtime,
            ).example_selection_view()

            pronunciation_menu = next(
                child
                for child in view.children
                if isinstance(child, RebuildSensePronunciationMenu)
            )
            self.assertEqual(
                pronunciation_menu.placeholder,
                "Choose kana for this sense...",
            )
            self.assertIn(
                "Kana: `pi\u00e1ny\u00ed`",
                view.current_payload().embeds[0].description,
            )
            interaction = FakeDiscordInteraction(user_id=123)
            with patch.object(split_subject.asyncio, "to_thread", _immediate_to_thread):
                await partial(view.save_selection, button=view.finalize)(interaction)

            self.assertEqual(
                runtime.migrate_calls[0]["sense_pronunciations"],
                {"b0:s1": guoyu.value},
            )
            self.assertIn(guoyu.value, state.note_key)

    async def test_example_menu_and_custom_modals_update_repository_state(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            candidate = _candidate("b0:s1")
            session_id, sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
                examples_by_option={"b0:s1": (candidate,)},
                preserve_option_id="b0:s1",
            )
            navigator = _navigator(session_id, sessions, runtime)
            menu = next(
                item
                for item in navigator.example_selection_view().children
                if isinstance(item, RebuildExampleSelectionMenu)
            )
            menu._values = [candidate.option_id]
            selected = FakeDiscordInteraction()
            await menu.callback(selected)
            selected.response.edits[-1]["view"].stop()

            empty_session_id, empty_sessions = _store_rebuild_session(
                _sample_state(),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1",),
                examples_by_option={"b0:s1": ()},
                preserve_option_id="b0:s1",
            )
            empty_menu = next(
                item
                for item in _navigator(
                    empty_session_id,
                    empty_sessions,
                    runtime,
                ).example_selection_view().children
                if isinstance(item, RebuildExampleSelectionMenu)
            )
            self.assertTrue(empty_menu.disabled)

            example_modal = navigator.custom_example_modal()
            _text_input_set_value(example_modal.sentence_input, "")
            rejected = FakeDiscordInteraction()
            await example_modal.on_submit(rejected)
            self.assertEqual(
                rejected.response.sent_messages[-1]["content"],
                "Example sentence is required.",
            )
            _text_input_set_value(example_modal.sentence_input, "custom sentence")
            _text_input_set_value(example_modal.source_input, "source")
            accepted = FakeDiscordInteraction()
            await example_modal.on_submit(accepted)
            accepted.response.edits[-1]["view"].stop()

            definition_modal = navigator.custom_definition_modal(
                default_definition="",
                default_source="custom",
            )
            _text_input_set_value(definition_modal.definition_input, "")
            rejected = FakeDiscordInteraction()
            await definition_modal.on_submit(rejected)
            self.assertEqual(
                rejected.response.sent_messages[-1]["content"],
                "Definition cannot be empty.",
            )
            _text_input_set_value(
                definition_modal.definition_input, "custom definition"
            )
            _text_input_set_value(definition_modal.source_input, "")
            accepted = FakeDiscordInteraction()
            await definition_modal.on_submit(accepted)
            accepted.response.edits[-1]["view"].stop()

    async def test_finalize_failure_cancel_and_refresh_failure_preserve_state(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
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
            view = _navigator(
                session_id,
                sessions,
                runtime,
                edit_message=FakeDiscordMessage(
                    raise_edit=RuntimeError("refresh failed")
                ),
            ).example_selection_view()
            with (
                patch.object(
                    runtime,
                    "migrate_unsplit_rebuild_selection",
                    side_effect=RuntimeError("migration failed"),
                ),
                patch.object(split_subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                interaction = FakeDiscordInteraction()
                await partial(view.save_selection, button=view.finalize)(interaction)
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "Split rebuild failed: migration failed",
            )

            summary = UpsertSummary(
                parsed_terms=[],
                total_candidates=0,
                added=0,
                updated=0,
                rejected=0,
                candidates=[
                    AltFormPatch("other", ()),
                    GeneratedNoteCandidate(
                        term="other",
                        note_key="other-key",
                        fields={},
                        tags=[],
                        media=[],
                    ),
                ],
                messages=[],
                positioning_results=[],
                mutation=no_change_mutation(MutationIdentity("rebuild-test")),
            )
            view._update_preserved_state(
                summary,
                preview=view.preview,
                selection=view.rebuild_selection,
                state=view.state,
            )
            await view._refresh_edit_message()
            canceled = FakeDiscordInteraction()
            await _item_with_label(view, "Cancel").callback(canceled)
            self.assertIsNone(sessions.get(session_id).rebuild)
            view.stop()

class RebuildCardsPreviewTests(unittest.IsolatedAsyncioTestCase):
    def _view(
        self,
        runtime: FakeUiRuntime,
        *,
        edit_message: FakeDiscordMessage | None = None,
    ) -> tuple[RebuildConfirmView, object, object]:
        session_id, sessions = _store_edit_session(_sample_state())
        _, current = RebuildSessionService(sessions.store).set_preview(
            session_id,
            _preview(),
        )
        view = RebuildConfirmView(
            session_id,
            current.revision,
            edit_message or FakeDiscordMessage(),
            sessions=sessions,
            rebuild_sessions=RebuildSessionService(sessions.store),
            callback_scope=_runtime_provider(runtime, sessions),
            presenter=DiscordMessagePresenter(),
            view_factory=EditCardView,
        )
        return view, session_id, sessions

    async def test_confirmation_error_paths_are_revision_safe(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            view, session_id, sessions = self._view(runtime)

            wrong = FakeDiscordInteraction(user_id=999)
            await _item_with_label(view, "Save").callback(wrong)
            self.assertEqual(
                wrong.response.sent_messages[-1]["content"], "Not your session."
            )
            wrong = FakeDiscordInteraction(user_id=999)
            await _item_with_label(view, "Discard").callback(wrong)
            self.assertEqual(
                wrong.response.sent_messages[-1]["content"], "Not your session."
            )

            RebuildSessionService(sessions.store).begin_preview_save(
                session_id,
                view.preview_revision,
            )
            saving = FakeDiscordInteraction()
            await _item_with_label(view, "Discard").callback(saving)
            self.assertEqual(
                saving.response.sent_messages[-1]["content"],
                "This rebuild preview is already being saved.",
            )
            RebuildSessionService(sessions.store).cancel_preview_save(
                session_id,
                view.preview_revision,
            )
            RebuildSessionService(sessions.store).set_preview(
                session_id,
                _preview(),
            )
            stale = FakeDiscordInteraction()
            await _item_with_label(view, "Discard").callback(stale)
            self.assertEqual(
                stale.response.sent_messages[-1]["content"],
                "This rebuild preview is no longer current.",
            )

            sessions.discard(session_id)
            await view.on_timeout()
            view.stop()

    async def test_save_handles_lost_session_and_nonfatal_refresh_failure(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            view, session_id, sessions = self._view(runtime)

            def fail_after_discard(*args: object, **kwargs: object) -> None:
                sessions.discard(session_id)
                raise RuntimeError("save failed")

            with (
                patch.object(runtime, "save_rebuild_preview", fail_after_discard),
                patch.object(
                    subject.asyncio,
                    "to_thread",
                    _immediate_to_thread,
                ),
            ):
                interaction = FakeDiscordInteraction()
                await _item_with_label(view, "Save").callback(interaction)
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "The card operation could not finish. Review the current result before retrying.",
            )
            view.stop()

            runtime = FakeUiRuntime(Path(temp_dir) / "other-media")
            view, _, _ = self._view(
                runtime,
                edit_message=FakeDiscordMessage(
                    raise_edit=RuntimeError("refresh failed")
                ),
            )
            with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
                interaction = FakeDiscordInteraction()
                await _item_with_label(view, "Save").callback(interaction)
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "Card rebuilt.\n"
                "Pre-write collection sync was not requested. No local changes were needed.",
            )

    async def test_send_preview_reports_split_boundary_failures_and_clears_progress(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            kwargs = {
                "sessions": sessions,
                "rebuild_sessions": RebuildSessionService(sessions.store),
                "callback_scope": _runtime_provider(runtime, sessions),
                "presenter": DiscordMessagePresenter(),
                "view_factory": EditCardView,
            }

            with (
                patch.object(
                    runtime,
                    "build_rebuild_split_preview",
                    side_effect=RuntimeError("split failed"),
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                interaction = FakeDiscordInteraction()
                await subject.send_rebuild_preview(
                    interaction,
                    TRAD_WUSHI,
                    session_id,
                    **kwargs,
                )
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "Could not prepare the card preview. Please try Rebuild Card again.",
            )

            with (
                patch.object(
                    runtime,
                    "schedule_summary_for_state",
                    side_effect=RuntimeError("schedule failed"),
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                interaction = FakeDiscordInteraction()
                await subject.send_rebuild_preview(
                    interaction,
                    TRAD_WUSHI,
                    session_id,
                    **kwargs,
                )
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                "Could not load the card schedule. Please try Rebuild Card again.",
            )

            RebuildSessionService(sessions.store).set_selection(
                session_id,
                RebuildSelectionState(
                    word=TRAD_WUSHI,
                    schedule_summary=CardScheduleSummary(1, (1,), False),
                    selection=SelectiveSenseSelection(_split_preview()),
                ),
            )
            with patch.object(subject.asyncio, "to_thread", _immediate_to_thread):
                interaction = FakeDiscordInteraction()
                await subject.send_rebuild_preview(
                    interaction,
                    TRAD_WUSHI,
                    session_id,
                    edit_message=FakeDiscordMessage(),
                    allow_split_prompt=False,
                    **kwargs,
                )
            self.assertIsNone(sessions.get(session_id).rebuild)
            interaction.followup.sent[-1]["view"].stop()

    async def test_delivery_failure_discards_only_current_preview(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_edit_session(_sample_state())
            kwargs = {
                "sessions": sessions,
                "rebuild_sessions": RebuildSessionService(sessions.store),
                "callback_scope": _runtime_provider(runtime, sessions),
                "presenter": DiscordMessagePresenter(),
                "view_factory": EditCardView,
                "allow_split_prompt": False,
            }

            delivery = AsyncMock(side_effect=[None, RuntimeError("delivery failed")])
            with (
                patch.object(subject, "send_discord_payload", delivery),
                patch.object(
                    subject.asyncio,
                    "to_thread",
                    _immediate_to_thread,
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "delivery failed"):
                    await subject.send_rebuild_preview(
                        FakeDiscordInteraction(),
                        TRAD_WUSHI,
                        session_id,
                        **kwargs,
                    )
            self.assertIsNone(sessions.get(session_id).rebuild_preview)
            self.assertEqual(len(runtime.rebuild_discard_calls), 1)

            async def replace_before_failure(*args: object, **kwargs: object) -> None:
                if replace_before_failure.calls == 0:
                    replace_before_failure.calls += 1
                    return
                current = sessions.get(session_id).rebuild_preview
                assert current is not None
                RebuildSessionService(sessions.store).clear_preview(
                    session_id,
                    current.revision,
                )
                raise RuntimeError("late delivery failed")

            replace_before_failure.calls = 0
            with (
                patch.object(
                    subject,
                    "send_discord_payload",
                    replace_before_failure,
                ),
                patch.object(subject.asyncio, "to_thread", _immediate_to_thread),
            ):
                with self.assertRaisesRegex(RuntimeError, "late delivery failed"):
                    await subject.send_rebuild_preview(
                        FakeDiscordInteraction(),
                        TRAD_WUSHI,
                        session_id,
                        **kwargs,
                    )
            self.assertEqual(len(runtime.rebuild_discard_calls), 1)

    async def test_rebuild_shared_claim_feedback_and_delivered_preview_expiry(self):
        from tests.helpers.example_translations import HeldExecutor
        from anki_builder_app.concurrency.execution import ProviderExecutor
        with TemporaryDirectory() as directory:
            runtime = FakeRebuildSplitRuntime(Path(directory) / "media")
            session_id, sessions = _store_edit_session(_sample_state())
            scope = _runtime_provider(runtime, sessions)
            executor = HeldExecutor()
            default_get = scope.container.get
            scope.container.get = lambda dependency: executor if dependency is ProviderExecutor else default_get(dependency)
            services = RebuildSessionService(sessions.store)
            editor = FakeDiscordMessage()
            kwargs = dict(sessions=sessions, rebuild_sessions=services, callback_scope=scope,
                          presenter=DiscordMessagePresenter(), view_factory=EditCardView,
                          edit_message=editor, allow_split_prompt=False)
            interaction = FakeDiscordInteraction()
            pending = asyncio.create_task(subject.send_rebuild_preview(interaction, TRAD_WUSHI, session_id, **kwargs))
            try:
                await executor.started.wait()
                other = FakeDiscordInteraction()
                await subject.send_rebuild_preview(other, TRAD_WUSHI, session_id, **kwargs)
                self.assertTrue(other.followup.sent[0]["ephemeral"])
                self.assertIn("Please wait", other.followup.sent[0]["content"])
                self.assertEqual(len(executor.users), 1)
            finally:
                executor.release.set()
                await pending
            view = interaction.followup.sent[-1]["view"]
            self.assertIsNotNone(view.preview_message)
            services.begin_preview_save(session_id, view.preview_revision)
            await view.on_timeout()
            self.assertEqual(view.preview_message.message.edits, [])
            services.cancel_preview_save(session_id, view.preview_revision)
            await view.on_timeout()
            self.assertIn("expired", view.preview_message.message.edits[-1]["content"])
            self.assertIsNone(view.preview_message.message.edits[-1]["view"])
            self.assertEqual(editor.edits, [])

    def test_state_error_content_distinguishes_saving_from_stale(self) -> None:
        self.assertEqual(
            subject._rebuild_preview_state_error_content(
                RebuildPreviewSaveInProgressError("saving")
            ),
            "This rebuild preview is already being saved.",
        )
        self.assertEqual(
            subject._rebuild_preview_state_error_content(RuntimeError("stale")),
            "This rebuild preview is no longer current.",
        )


if __name__ == "__main__":
    unittest.main()
