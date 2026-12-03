"""Focused tests for selective-add example-stage callbacks."""

from __future__ import annotations

from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from tests.helpers.beginner_forms import FormDictionaryFixture
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from functools import partial
from unittest.mock import AsyncMock, Mock, patch, sentinel

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate, CorpusExampleLookupResult, LATENCY_SYNC,
)
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerTatoebaCandidateProvider
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource, TatoebaSettings
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.workflows.selective_add_examples import SelectiveSenseExampleWorkflow
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.languages.chinese.script import to_simplified

from anki_builder_app.deck_content.mutation_results import (
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveCardState,
    SelectiveCardStateSnapshot,
    SelectiveExampleCandidate,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.examples import (
    ExampleSelectionView,
    ExampleSelectionMenu,
    SensePronunciationMenu,
    SelectiveCustomExampleModal,
    SelectiveSenseDefinitionModal,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
)
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    FIRST_READING,
    OPTION_ID,
    SECOND_READING,
    FakeInteraction,
    SelectiveViewContainer,
    buttons_by_label,
    card_entry,
    immediate_to_thread,
    preview_with_option_state,
    select_by_type,
    selective_context,
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction
from anki_builder_app.interfaces.discord.workflows.bilingual_examples import BilingualExampleMenu


SECOND_OPTION_ID = "b0:s2"
THIRD_OPTION_ID = "b0:s3"


class SelectiveExampleModalOwnershipTests(unittest.TestCase):
    def test_beginner_harder_fallback_is_visible_in_example_picker(self) -> None:
        sessions, session_id = store_selection(
            selective_preview(), selected_option_ids=(OPTION_ID,)
        )
        candidate = SelectiveExampleCandidate(
            option_id=f"{OPTION_ID}:corpus:1",
            text="這是一個適合練習的例句。",
            translation="A practice sentence.",
            source_label="corpus",
            source_filter="all",
            example_source="corpus",
            example_flag="",
            difficulty_note="Best available — this example may be harder than Beginner.",
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_generated_examples((candidate,)),
        )

        fields = _example_view(sessions, session_id).current_payload().embeds[0].fields

        self.assertIn("Best available", fields[-1].value)
        self.assertIn(candidate.text, fields[-1].value)

    def test_intruder_custom_example_is_rejected_before_selection_mutation(
        self,
    ) -> None:
        sessions, session_id = store_selection(
            selective_preview(),
            selected_option_ids=(OPTION_ID,),
        )
        modal = SelectiveCustomExampleModal(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        before = sessions.get(session_id)
        interaction = FakeDiscordInteraction(user_id=999)

        with patch.object(sessions, "update", wraps=sessions.update) as update:
            asyncio.run(modal.on_submit(interaction))

        update.assert_not_called()
        after = sessions.get(session_id)
        self.assertIs(after.selection, before.selection)
        self.assertEqual(after.selection_revision, before.selection_revision)
        self.assertEqual(
            interaction.response.sent_messages,
            [{"content": "Not your session.", "ephemeral": True}],
        )

    def test_intruder_sense_definition_is_rejected_before_selection_mutation(
        self,
    ) -> None:
        sessions, session_id = store_selection(
            selective_preview(),
            selected_option_ids=(OPTION_ID,),
        )
        modal = SelectiveSenseDefinitionModal(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        before = sessions.get(session_id)
        interaction = FakeDiscordInteraction(user_id=999)

        with patch.object(sessions, "update", wraps=sessions.update) as update:
            asyncio.run(modal.on_submit(interaction))

        update.assert_not_called()
        after = sessions.get(session_id)
        self.assertIs(after.selection, before.selection)
        self.assertEqual(after.selection_revision, before.selection_revision)
        self.assertEqual(
            interaction.response.sent_messages,
            [{"content": "Not your session.", "ephemeral": True}],
        )


class MixedSplitWritePresentationTests(unittest.TestCase):
    def test_mixed_states_use_save_label_and_show_exact_write_plan(self) -> None:
        preview = _two_sense_preview()
        first, second = preview.options
        third = replace(
            second,
            option_id=THIRD_OPTION_ID,
            sense_index=3,
            definition="third sense",
            note_key=f"{first.base_note_key}|sense|3",
        )
        preview = replace(
            preview,
            options=(
                replace(first, card_state=SelectiveCardState.NEW),
                replace(
                    second,
                    card_state=SelectiveCardState.EXISTING_SUSPENDED,
                ),
                replace(
                    third,
                    card_state=SelectiveCardState.EXISTING_NO_CARDS,
                ),
            ),
        )
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(
                OPTION_ID,
                SECOND_OPTION_ID,
                THIRD_OPTION_ID,
            ),
        )

        view = _example_view(sessions, session_id)
        fields = {
            field.name: field.value for field in view.current_payload().embeds[0].fields
        }

        self.assertIn("Review cards", buttons_by_label(view))
        self.assertEqual(
            fields["Save Plan"],
            (
                "Save Split Cards will add 1 new card, update 1 existing card, "
                "and recreate cards for 1 existing note with no cards."
            ),
        )


class SensePronunciationMenuTests(unittest.TestCase):
    """A sense reading change must refresh state before example review resumes."""

    def test_selection_refreshes_state_and_redraws_update_action(self) -> None:
        original = selective_preview()
        refreshed = preview_with_option_state(
            original,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        view = _example_view(sessions, session_id)
        menu = select_by_type(view, SensePronunciationMenu)
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        def refresh_after_ack(*args, **kwargs):
            self.assertEqual(len(interaction.response.edits), 1)
            self.assertEqual(
                len(interaction.response.edits[-1]["view"].children),
                0,
            )
            del args, kwargs
            return refreshed

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                side_effect=refresh_after_ack,
            ) as refresh,
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(
            selection.pronunciation_selection_map,
            {OPTION_ID: SECOND_READING},
        )
        self.assertIs(selection.preview, refreshed)
        self.assertEqual(
            refresh.call_args.kwargs,
            {
                "bundle_pronunciations": {},
                "sense_pronunciations": {OPTION_ID: SECOND_READING},
            },
        )
        redrawn = interaction.message.edits[-1]["view"]
        self.assertIn("Review cards", buttons_by_label(redrawn))
        self.assertIn(
            "Existing · Suspended",
            interaction.message.edits[-1]["embeds"][0].description,
        )

    def test_refresh_failure_keeps_prior_reading_and_explains_retry(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID,),
        )
        menu = select_by_type(
            _example_view(sessions, session_id),
            SensePronunciationMenu,
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                side_effect=RuntimeError("Anki unavailable"),
            ),
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(
            selection.pronunciation_selection_map,
            {OPTION_ID: FIRST_READING},
        )
        self.assertIs(selection.preview, preview)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(len(interaction.message.edits), 1)
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": (
                        "Could not refresh the target card state: "
                        "Anki unavailable"
                    ),
                    "ephemeral": True,
                }
            ],
        )

    def test_superseded_refresh_does_not_restore_a_skipped_sense(self) -> None:
        original = selective_preview()
        refreshed = preview_with_option_state(
            original,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        menu = select_by_type(
            _example_view(sessions, session_id),
            SensePronunciationMenu,
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        def refresh(*args, **kwargs):
            del args, kwargs
            sessions.update(
                session_id,
                lambda selection: selection.without_current_option(),
            )
            return refreshed

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                side_effect=refresh,
            ),
        ):
            asyncio.run(menu.callback(interaction))

        selection = sessions.get(session_id).selection
        self.assertEqual(selection.selected_option_ids, ())
        self.assertIs(selection.preview, original)
        self.assertEqual(interaction.response.defers, [])
        self.assertEqual(len(interaction.response.edits), 1)
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent,
            [
                {
                    "content": (
                        "This preview changed while its card state was refreshing. "
                        "Choose the pronunciation again."
                    ),
                    "ephemeral": True,
                }
            ],
        )

    def test_refresh_blocks_finalize_for_a_new_unsplit_family_conflict(self) -> None:
        original = selective_preview()
        blocked_base = BASE_NOTE_KEY.replace(FIRST_READING, SECOND_READING)
        blocked_option = replace(
            original.options[0],
            pronunciation=SECOND_READING,
            base_note_key=blocked_base,
            note_key=f"{blocked_base}|sense|1",
        )
        refreshed = replace(
            original,
            options=(blocked_option,),
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        blocked_base,
                        SelectiveCardState.EXISTING_SUSPENDED,
                        is_target=False,
                    ),
                ),
            ),
        )
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        menu = select_by_type(
            _example_view(sessions, session_id),
            SensePronunciationMenu,
        )
        menu._values = [SECOND_READING]
        interaction = FakeInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                return_value=refreshed,
            ),
        ):
            asyncio.run(menu.callback(interaction))

        redrawn = interaction.message.edits[-1]["view"]
        blocked_button = buttons_by_label(redrawn)[
            "Use /edit for Blocked Sense"
        ]
        self.assertTrue(blocked_button.disabled)
        blocked_field = next(
            field
            for field in interaction.message.edits[-1]["embeds"][0].fields
            if field.name == "Blocked Split Routes"
        )
        self.assertIn("Existing · Suspended", blocked_field.value)
        self.assertIn(SECOND_READING, blocked_field.value)

        stale_interaction = FakeInteraction()
        asyncio.run(blocked_button.callback(stale_interaction))
        self.assertIn("cannot be saved here", stale_interaction.response.messages[0]["content"])
        self.assertIn("use /edit", stale_interaction.response.messages[0]["content"])


class GenerationFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_disables_controls_and_admits_only_one_request(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor
        from tests.helpers.example_translations import HeldExecutor
        sessions, sid = store_selection(_two_sense_preview(), selected_option_ids=(OPTION_ID, SECOND_OPTION_ID))
        view = _example_view(sessions, sid)
        held = HeldExecutor()
        get = view.container.get
        view.container.get = lambda dependency: held if dependency is ProviderExecutor else get(dependency)
        click = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.examples.generate_llm_examples_for_request", return_value=()):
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
        self.assertFalse(sessions.get(sid).refreshing)
        self.assertIn("No examples", click.followup.sent[-1]["content"])
        await view.container.preview_tasks.aclose()


class GenerateLlmExampleRaceTests(unittest.TestCase):
    def test_generation_claim_rejects_navigation_until_candidates_are_ready(self) -> None:
        preview = _two_sense_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID, SECOND_OPTION_ID),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()
        generated = (
            SelectiveExampleCandidate(
                f"{OPTION_ID}:llm",
                "generated for the first sense",
                "",
                "LLM",
                "llm",
                "generated",
                "LLM",
            ),
        )

        def generate(*args, **kwargs):
            del args, kwargs
            from anki_builder_app.interfaces.discord.edit_sessions.models import SelectiveAddRefreshInProgressError
            with self.assertRaises(SelectiveAddRefreshInProgressError):
                sessions.navigate(session_id, lambda selection: selection.with_index(1))
            return generated

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.generate_llm_examples_for_request",
                side_effect=generate,
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Generate examples"].callback(
                    interaction
                )
            )

        selection = sessions.get(session_id).selection
        self.assertEqual(selection.current_option_id, OPTION_ID)
        self.assertEqual(selection.examples_by_option[OPTION_ID], generated)
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertIsInstance(interaction.message.edits[-1]["view"], ExampleSelectionView)


class ManualSplitWriteClaimTests(unittest.TestCase):
    def test_mixed_save_authorizes_recreation_for_cardless_sense(self) -> None:
        preview = _two_sense_preview()
        first, second = preview.options
        preview = replace(
            preview,
            options=(
                replace(first, card_state=SelectiveCardState.NEW),
                replace(
                    second,
                    card_state=SelectiveCardState.EXISTING_NO_CARDS,
                ),
            ),
        )
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID, SECOND_OPTION_ID),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in the first example"
            ),
        )
        sessions.navigate(
            session_id,
            lambda selection: selection.with_index(1),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in the second example"
            ),
        )
        container = SelectiveViewContainer()
        original_get = container.get
        container.get = lambda dependency: (
            object()
            if dependency is DiscordMessagePresenter
            else original_get(dependency)
        )
        view = ExampleSelectionView(
            session_id,
            sessions=sessions,
            container=container,
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.send_add_cards_summary_with_actions",
                new_callable=AsyncMock,
            ),
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        self.assertTrue(upsert.call_args.kwargs["recreate_missing_cards"])
        self.assertEqual(
            interaction.response.edits[0]["content"],
            "Saving 2 split cards.",
        )

    def test_claim_blocks_cancel_navigation_and_queued_second_finalize(self) -> None:
        async def scenario() -> None:
            sessions, session_id = store_selection(
                selective_preview(),
                selected_option_ids=(OPTION_ID,),
            )
            sessions.update(
                session_id,
                lambda selection: selection.with_custom_example(
                    "term appears in this example"
                ),
            )
            container = SelectiveViewContainer()
            original_get = container.get
            container.get = lambda dependency: (
                object()
                if dependency is DiscordMessagePresenter
                else original_get(dependency)
            )
            view = ExampleSelectionView(
                session_id,
                sessions=sessions,
                container=container,
                context=selective_context(),
            )
            started = asyncio.Event()
            release = asyncio.Event()

            async def blocked_to_thread(function, /, *args, **kwargs):
                del function, args, kwargs
                started.set()
                await release.wait()
                return object()

            first = FakeDiscordInteraction()
            second = FakeDiscordInteraction()
            canceled = FakeDiscordInteraction()
            navigated = FakeDiscordInteraction()
            buttons = buttons_by_label(view)
            with (
                patch(
                    "anki_builder_app.interfaces.discord.workflows."
                    "selective_add.examples.asyncio.to_thread",
                    blocked_to_thread,
                ),
                patch(
                    "anki_builder_app.interfaces.discord.workflows."
                    "selective_add.examples.send_add_cards_summary_with_actions",
                    new_callable=AsyncMock,
                ) as send_summary,
            ):
                write = asyncio.create_task(
                    partial(view.save_selection, button=view.finalize)(first)
                )
                await started.wait()

                self.assertTrue(sessions.get(session_id).saving)
                await buttons["Cancel"].callback(canceled)
                await buttons["Previous"].callback(navigated)
                await partial(view.save_selection, button=view.finalize)(second)

                for interaction in (canceled, navigated, second):
                    self.assertIn(
                        "in progress",
                        interaction.response.sent_messages[-1]["content"],
                    )
                release.set()
                await write

            send_summary.assert_awaited_once()
            with self.assertRaises(EditSessionNotFound):
                sessions.get(session_id)
            self.assertEqual(len(first.response.edits[-1]["view"].children), 0)
            self.assertIsNone(first.message.edits[-1]["view"])

        asyncio.run(scenario())

    def test_display_failure_leaves_manual_save_available(self):
        sessions, session_id = store_selection(
            selective_preview(), selected_option_ids=(OPTION_ID,)
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        before = sessions.get(session_id).selection
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.display_for_request",
            side_effect=RuntimeError("settings unavailable"),
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(
                    FakeDiscordInteraction()
                )
            )
        self.assertFalse(sessions.get(session_id).saving)
        self.assertEqual(sessions.get(session_id).selection, before)
        # A retry can claim the unchanged selection; no write was started.
        selection, revision = sessions.begin_manual_save(
            session_id,
            expected_selection_revision=sessions.get(session_id).selection_revision,
            expected_review_revision=sessions.get(
                session_id
            ).auto_split_review_revision,
        )
        self.assertEqual(selection, before)
        sessions.cancel_manual_save(session_id, claimed_revision=revision)

    def test_precommit_failure_releases_claim_and_restores_controls(self) -> None:
        sessions, session_id = store_selection(
            selective_preview(),
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()

        async def failed_to_thread(function, /, *args, **kwargs):
            del function, args, kwargs
            raise RuntimeError("precommit failure")

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add."
            "examples.asyncio.to_thread",
            failed_to_thread,
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            ExampleSelectionView,
        )
        self.assertEqual(
            interaction.followup.sent[-1]["content"],
            "Add split cards failed: The card operation could not finish. "
            "Review the current result before retrying.",
        )

    def test_new_to_existing_drift_refreshes_and_requires_second_write(
        self,
    ) -> None:
        original = preview_with_option_state(
            selective_preview(),
            SelectiveCardState.NEW,
        )
        initial_entry = original.card_state_snapshot.split_cards[0]
        refreshed = preview_with_option_state(
            original,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                side_effect=SelectiveCardStateDriftError(
                    initial_entry,
                    "an existing note",
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        upsert.assert_called_once()
        refresh.assert_called_once()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("Review the refreshed card states", final["content"])
        self.assertIn("Review cards", buttons_by_label(final["view"]))

    def test_remote_conflict_refreshes_manual_preview_for_second_save(
        self,
    ) -> None:
        original = preview_with_option_state(
            selective_preview(),
            SelectiveCardState.NEW,
        )
        refreshed = replace(original, usage_notes="authoritative")
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.send_add_cards_summary_with_actions"
            ) as summary,
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        upsert.assert_called_once()
        refresh.assert_called_once()
        summary.assert_not_called()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("did not survive Anki sync", final["content"])
        self.assertIn("authoritative Anki state", final["content"])
        self.assertIn("Review cards", buttons_by_label(final["view"]))

    def test_remote_conflict_redraw_failure_expires_split_session_even_when_cleanup_raises(
        self,
    ) -> None:
        original = preview_with_option_state(
            selective_preview(),
            SelectiveCardState.NEW,
        )
        refreshed = replace(original, usage_notes="authoritative")
        sessions, session_id = store_selection(
            original,
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()
        interaction.message.edit = AsyncMock(
            side_effect=RuntimeError("refreshed split redraw failed")
        )
        original_discard = sessions.discard

        def discard_then_raise(target_session_id):
            original_discard(target_session_id)
            raise RuntimeError("session cleanup acknowledgement failed")

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
            patch.object(
                sessions,
                "discard",
                side_effect=discard_then_raise,
            ) as discard,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.LOGGER.exception"
            ),
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        refresh.assert_called_once()
        interaction.message.edit.assert_awaited_once()
        discard.assert_called_once_with(session_id)
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        deliver_terminal.assert_awaited_once()
        terminal = deliver_terminal.await_args.args[1]
        self.assertIn("did not survive Anki sync", terminal)
        self.assertIn("required second-save controls", terminal)
        self.assertIn("run `/addcards` again", terminal)
        self.assertIn("Nothing will be retried automatically", terminal)

    def test_postcommit_summary_failure_uses_terminal_delivery_contract(
        self,
    ) -> None:
        sessions, session_id = store_selection(
            selective_preview(),
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        container = SelectiveViewContainer()
        original_get = container.get
        container.get = lambda dependency: (
            object()
            if dependency is DiscordMessagePresenter
            else original_get(dependency)
        )
        view = ExampleSelectionView(
            session_id,
            sessions=sessions,
            container=container,
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.send_add_cards_summary_with_actions",
                side_effect=RuntimeError("Discord unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.LOGGER.exception"
            ),
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        upsert.assert_called_once()
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )

    def test_postcommit_finalization_failure_is_not_silent(self) -> None:
        sessions, session_id = store_selection(
            selective_preview(),
            selected_option_ids=(OPTION_ID,),
        )
        sessions.update(
            session_id,
            lambda selection: selection.with_custom_example(
                "term appears in this example"
            ),
        )
        view = _example_view(sessions, session_id)
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.upsert_split_for_request",
                return_value=object(),
            ) as upsert,
            patch.object(
                sessions,
                "finish_manual_save",
                side_effect=RuntimeError("session store unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "examples.LOGGER.exception"
            ),
        ):
            asyncio.run(
                partial(view.save_selection, button=view.finalize)(interaction)
            )

        upsert.assert_called_once()
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "could not be finalized. Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )


def _two_sense_preview():
    preview = selective_preview()
    first = preview.options[0]
    second = replace(
        first,
        option_id=SECOND_OPTION_ID,
        sense_index=2,
        definition="second sense",
        note_key=f"{first.base_note_key}|sense|2",
    )
    return replace(preview, options=(first, second))


class BeginnerSelectionPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_retrieved_tatoeba_and_weaker_fallback_survive_preview_and_confirmation(self):
        """Exercise the source -> workflow -> session -> Discord callback handoff."""
        original = "我每天刷兩次牙。"
        english = "I brush my teeth twice every day."
        preview = replace(
            selective_preview(), term="刷牙", primary="刷牙", secondary="",
            language_pack_id="chinese", example_difficulty="beginner",
        )
        preview = replace(preview, options=(replace(preview.options[0], definition="to brush teeth"),))
        raw = [
            {"text": f"“第{i}段：我在回忆从前那些复杂的事情，仍然每天刷牙。", "translations": []}
            for i in range(19)
        ]
        raw.append({"text": original, "translations": [{"lang": "eng", "text": english}]})
        http = Mock()
        http.execute.return_value = ExternalHttpResponse(200, json.dumps({"data": raw}).encode(), "utf-8", ())
        tagged_texts = []

        def pos_model(sentences, *, tasks):
            text = sentences[0]
            tagged_texts.append(text)
            if text == original:
                tokens, tags = ["我", "每天", "刷", "兩", "次", "牙", "。"], ["PN", "AD", "VV", "CD", "M", "NN", "PU"]
            else:
                prefix, term, suffix = text.partition("刷牙")
                tokens, tags = [prefix, term, suffix], ["NN", "VV", "PU"]
            return {"tok": [tokens], "pos": [tags]}

        corpus = Mock()
        weaker = tuple(
            CorpusExampleCandidate(
                text=f"第{i}个人回想起那些非常复杂的往事，仍然在每天早晨坚持认真刷牙。",
                translation="", source="Local corpus", source_id="literary",
                lookup_term="刷牙", example_source="corpus", example_flag="Literary",
                source_type="sqlite_index", latency_class=LATENCY_SYNC,
            ) for i in range(12)
        )
        # A script-equivalent untranslated duplicate must not replace Tatoeba's pair.
        duplicate = replace(weaker[0], text=to_simplified(original))
        corpus.lookup.return_value = CorpusExampleLookupResult((*weaker, duplicate), ())
        registry = Mock()
        registry.source_ids_for_edit_filter.return_value = frozenset({"literary"})
        language = Mock(pack_id="chinese")
        language.example_lookup_terms.return_value = ["刷牙"]
        frequencies = Mock()
        frequencies.frequencies.side_effect = lambda terms, **kwargs: FrequencyLookupResult({word: 1000 for word in terms}, "")
        standard, generation = Mock(), Mock()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            settings = TatoebaSettings(root / "result.json", root / "sentences.json", "https://example.invalid", 0, 1, 20, 10, "TEST_MODEL")
            source = TatoebaExampleSource(settings, http)
            workflow = SelectiveSenseExampleWorkflow(
                language, corpus, registry, standard, generation,
                BeginnerTatoebaCandidateProvider(source, "profile:chooser-test"),
                difficulty="beginner", beginner_ranker=ChineseBeginnerExampleRanker(frequencies, to_simplified, INITIAL_BEGINNER_POLICY),
                beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
            )
            with patch.object(source, "_get_hanlp", return_value=pos_model):
                choices = workflow.fetch_examples(preview, (OPTION_ID,))[OPTION_ID]
            self.assertEqual(len(choices), 12)
            chosen = next(candidate for candidate in choices if candidate.example_source == "tatoeba")
            self.assertEqual((chosen.text, chosen.translation), (original, english))
            self.assertEqual(tagged_texts[-1], original)
            self.assertEqual(len(tagged_texts), 20)
            self.assertEqual(http.execute.call_args.args[0].params["limit"], 20)
            standard.find.assert_not_called()
            self.assertEqual(corpus.lookup.call_args.args[0].selection_policy, "chinese_beginner_v1")
            # Reopening the source must retain the same results without HTTP/POS work.
            restarted = replace(workflow, beginner_tatoeba_provider=BeginnerTatoebaCandidateProvider(TatoebaExampleSource(settings, http), "profile:chooser-test"))
            self.assertEqual(restarted.fetch_examples(preview, (OPTION_ID,))[OPTION_ID], choices)
            http.execute.assert_called_once()

        sessions, session_id = store_selection(preview, selected_option_ids=(OPTION_ID,))
        sessions.update(session_id, lambda selection: selection.with_generated_examples(choices))
        view = _example_view(sessions, session_id)
        menu = select_by_type(view, BilingualExampleMenu)
        self.assertEqual(len(menu.options), 5)
        while chosen.option_id not in [option.value for option in menu.options]:
            await buttons_by_label(view)["Next examples"].callback(FakeInteraction())
            menu = select_by_type(view, BilingualExampleMenu)
        menu._values = [chosen.option_id]
        interaction = FakeInteraction()
        await menu.callback(interaction)
        drafted = interaction.response.edits[-1]["view"]
        self.assertEqual(sessions.get(session_id).selection.selected_examples, {})
        rendered = "\n".join(field.value for field in drafted.current_payload().embeds[0].fields)
        self.assertIn(original, rendered)
        self.assertIn(english, rendered)
        self.assertIn("tatoeba", rendered.lower())
        self.assertTrue(drafted.finalize.disabled)
        confirmed = FakeInteraction()
        await buttons_by_label(drafted)["Use this example"].callback(confirmed)
        selection = sessions.get(session_id).selection
        self.assertEqual(selection.selected_examples[OPTION_ID], chosen)
        self.assertTrue(selection.complete)
        current = confirmed.response.edits[-1]["view"]
        self.assertFalse(current.finalize.disabled)

        fallback = next(candidate for candidate in choices if not candidate.translation)
        menu = select_by_type(current, BilingualExampleMenu)
        while fallback.option_id not in [option.value for option in menu.options]:
            await buttons_by_label(current)["Next examples"].callback(FakeInteraction())
            menu = select_by_type(current, BilingualExampleMenu)
        menu._values = [fallback.option_id]
        replacement = FakeInteraction()
        await menu.callback(replacement)
        pending = replacement.response.edits[-1]["view"]
        self.assertTrue(pending.finalize.disabled)
        self.assertEqual(sessions.get(session_id).selection.selected_examples[OPTION_ID], chosen)
        rendered = "\n".join(field.value for field in pending.current_payload().embeds[0].fields)
        self.assertIn("Translating English…", rendered)
        self.assertNotIn("Best available", rendered)
        self.assertNotIn("harder than Beginner", rendered)
        for _ in range(2):
            stale = FakeInteraction()
            await buttons_by_label(drafted)["Use this example"].callback(stale)
            self.assertTrue(stale.response.messages[-1]["ephemeral"])
        self.assertEqual(sessions.get(session_id).selection.selected_examples[OPTION_ID], chosen)
        await buttons_by_label(pending)["Use this example"].callback(FakeInteraction())
        self.assertEqual(sessions.get(session_id).selection.selected_examples[OPTION_ID], fallback)

    def setup_picker(self, *, difficulty="beginner", language="chinese", long=False):
        preview = replace(
            _two_sense_preview(),
            example_difficulty=difficulty,
            language_pack_id=language,
        )
        sessions, session_id = store_selection(
            preview, selected_option_ids=(OPTION_ID, SECOND_OPTION_ID)
        )
        candidates = tuple(
            SelectiveExampleCandidate(
                option_id=f"{OPTION_ID}:c{i}",
                text=("這是第七個例句，適合學習中文。" * (180 if long else 18))
                if i == 6
                else f"例句{i}。",
                translation=(
                    "This is the full translation of the seventh example. "
                    * (50 if long else 7)
                )
                if i == 6
                else "A sentence.",
                source_label="Source seven" if i == 6 else "corpus",
                source_filter="all",
                example_source="corpus",
                example_flag="",
                difficulty_note="Best available — this example may be harder than Beginner.",
            )
            for i in range(12)
        )
        sessions.update(
            session_id, lambda selection: selection.with_generated_examples(candidates)
        )
        return sessions, session_id, candidates

    async def preview_seventh(self, sessions, session_id):
        view = _example_view(sessions, session_id)
        await buttons_by_label(view)["Next examples"].callback(FakeInteraction())
        menu = select_by_type(view, BilingualExampleMenu)
        menu._values = [f"{OPTION_ID}:c6"]
        interaction = FakeInteraction()
        await menu.callback(interaction)
        return interaction.response.edits[-1]["view"]

    async def test_preview_reads_later_candidate_without_confirming_or_advancing(self):
        sessions, session_id, candidates = self.setup_picker()
        view = await self.preview_seventh(sessions, session_id)
        selection = sessions.get(session_id).selection
        self.assertEqual(selection.current_option_id, OPTION_ID)
        self.assertEqual(selection.selected_examples, {})
        fields = view.current_payload().embeds[0].fields
        text = "\n".join(field.value for field in fields)
        self.assertIn(candidates[6].text, text)
        self.assertIn(candidates[6].translation.strip(), text)
        self.assertIn("Source seven", text)
        self.assertNotIn("Best available", text)
        self.assertNotIn("harder than Beginner", text)
        self.assertEqual(len(select_by_type(view, BilingualExampleMenu).options), 5)
        interaction = FakeInteraction()
        await buttons_by_label(view)["Use this example"].callback(interaction)
        selection = sessions.get(session_id).selection
        self.assertEqual(selection.current_option_id, SECOND_OPTION_ID)
        self.assertEqual(selection.selected_examples[OPTION_ID], candidates[6])

    async def test_new_preview_makes_old_confirmation_stale_and_private(self):
        sessions, session_id, candidates = self.setup_picker()
        old = await self.preview_seventh(sessions, session_id)
        old_confirm = buttons_by_label(old)["Use this example"]
        menu = select_by_type(old, BilingualExampleMenu)
        menu._values = [candidates[7].option_id]
        await menu.callback(FakeInteraction())
        stale = FakeInteraction()
        await old_confirm.callback(stale)
        self.assertTrue(stale.response.messages[-1]["ephemeral"])
        self.assertEqual(sessions.get(session_id).selection.selected_examples, {})

    async def test_intruder_cannot_preview_or_confirm_and_duplicate_confirm_cannot_advance_twice(
        self,
    ):
        sessions, session_id, candidates = self.setup_picker()
        view = await self.preview_seventh(sessions, session_id)
        stranger = FakeInteraction()
        stranger.user.id = 456
        await buttons_by_label(view)["Use this example"].callback(stranger)
        self.assertTrue(stranger.response.messages[-1]["ephemeral"])
        self.assertEqual(sessions.get(session_id).selection.selected_examples, {})
        await buttons_by_label(view)["Use this example"].callback(FakeInteraction())
        duplicate = FakeInteraction()
        await buttons_by_label(view)["Use this example"].callback(duplicate)
        self.assertTrue(duplicate.response.messages[-1]["ephemeral"])
        self.assertEqual(
            tuple(sessions.get(session_id).selection.selected_examples), (OPTION_ID,)
        )

    async def test_unconfirmed_replacement_disables_save_without_overwriting_confirmed_choice(
        self,
    ):
        sessions, session_id, candidates = self.setup_picker()
        # One-sense review can already be complete when the user previews a replacement.
        sessions.update(
            session_id,
            lambda selection: (
                replace(selection, index=1)
                .without_current_option()
                .choose_example(candidates[0].option_id)
            ),
        )
        view = await self.preview_seventh(sessions, session_id)
        self.assertTrue(view.finalize.disabled)
        self.assertEqual(
            sessions.get(session_id).selection.selected_examples[OPTION_ID],
            candidates[0],
        )
        await buttons_by_label(view)["Use this example"].callback(FakeInteraction())
        self.assertEqual(
            sessions.get(session_id).selection.selected_examples[OPTION_ID],
            candidates[6],
        )

    async def test_missing_translation_is_plain_information_and_draft_remains_original(
        self,
    ):
        sessions, session_id, candidates = self.setup_picker()
        missing = replace(candidates[6], translation="")
        sessions.update(
            session_id,
            lambda selection: selection.with_generated_examples(
                (*candidates[:6], missing, *candidates[7:])
            ),
        )
        view = await self.preview_seventh(sessions, session_id)
        fields = view.current_payload().embeds[0].fields
        self.assertIn("Translating English…", [field.value for field in fields])
        self.assertFalse(
            any(
                "Beginner" in field.value or "Best available" in field.value
                for field in fields
            )
        )
        self.assertEqual(view.bilingual.preview.text, missing.text)

    async def test_long_content_has_full_text_attachment_and_bounded_embed(self):
        sessions, session_id, candidates = self.setup_picker(long=True)
        view = await self.preview_seventh(sessions, session_id)
        self.assertIn("Full text", buttons_by_label(view))
        payload = view.current_payload()
        self.assertLess(
            sum(
                len(field.value) + len(field.name) for field in payload.embeds[0].fields
            ),
            5000,
        )
        self.assertTrue(
            all(len(field.value) <= 1024 for field in payload.embeds[0].fields)
        )
        captured = []
        interaction = FakeInteraction()

        async def receive(**kwargs):
            self.assertTrue(kwargs["ephemeral"])
            captured.append(kwargs["file"].fp.read().decode("utf-8"))

        interaction.response.send_message = receive
        await buttons_by_label(view)["Full text"].callback(interaction)
        self.assertIn(candidates[6].text, captured[0])
        self.assertIn(candidates[6].translation.strip(), captured[0])
        self.assertEqual(sessions.get(session_id).selection.selected_examples, {})

    async def test_advanced_and_japanese_keep_existing_choose_and_advance(self):
        for difficulty, language in (("advanced", "japanese"), ("beginner", "japanese")):
            with self.subTest(difficulty=difficulty, language=language):
                sessions, session_id, candidates = self.setup_picker(
                    difficulty=difficulty, language=language
                )
                view = _example_view(sessions, session_id)
                self.assertNotIn("Use this example", buttons_by_label(view))
                menu = select_by_type(view, ExampleSelectionMenu)
                menu._values = [candidates[6].option_id]
                await menu.callback(FakeInteraction())
                self.assertEqual(
                    sessions.get(session_id).selection.current_option_id,
                    SECOND_OPTION_ID,
                )
                self.assertEqual(
                    sessions.get(session_id).selection.selected_examples[OPTION_ID],
                    candidates[6],
                )


def _example_view(sessions, session_id):
    return ExampleSelectionView(
        session_id,
        sessions=sessions,
        container=SelectiveViewContainer(),
        context=selective_context(),
    )


if __name__ == "__main__":
    unittest.main()
