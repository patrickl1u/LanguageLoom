from __future__ import annotations

from tests.helpers.discord_display import DisplayRequest, ChineseDisplayFormatter

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.concurrency.execution import MutationExecutor
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
)
from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload
from anki_builder_app.interfaces.discord.workflows.auto_split_dispositions import (
    AutoSplitCandidateMenu,
    AutoSplitExampleReplacementMenu,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review import (
    RebuildAutoSplitConfirmationView,
    RebuildAutoSplitCustomExampleModal,
    RebuildAutoSplitDispositionReviewView,
    RebuildAutoSplitExampleReplacementView,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation import (
    DefaultRebuildSplitNavigator,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.schedule import (
    RebuildScheduleSelectMenu,
    RebuildScheduleSelectionView,
)
from tests.helpers.discord_callbacks import InlineWorkExecutor


class RebuildAutoSplitDispositionReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmation_can_replace_one_example_without_losing_rebuild_state(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=True,
            second_active=True,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="two",
        )
        before = sessions.get(session_id)
        assert before.rebuild is not None
        before_schedule = before.rebuild.schedule_summary
        sibling_example = before.rebuild.selection.selected_examples["two"]
        alternate = SelectiveExampleCandidate(
            "one:manual-alternate",
            "manually reviewed replacement",
            "replacement translation",
            "Tatoeba",
            "selective-add",
            "corpus",
            "Tatoeba",
        )
        confirmation = navigator.auto_split_confirmation_view(index=0)
        interaction = _Interaction(message=navigator.edit_message)

        with (
            patch.object(
                DefaultRebuildSplitNavigator,
                "fetch_examples",
                return_value={"one": (alternate,)},
            ) as fetch_examples,
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            await _button(confirmation, "Change Example").callback(interaction)

        fetch_examples.assert_called_once_with(confirmation.preview, ("one",))
        self.assertIn(
            "Finding alternative examples",
            interaction.response.edits[-1]["content"],
        )
        replacement = navigator.edit_message.edits[-1]["view"]
        self.assertIsInstance(replacement, RebuildAutoSplitExampleReplacementView)
        self.assertIn(
            "Only this sense's example will change",
            replacement.current_payload().content,
        )
        menu = _replacement_menu(replacement)
        self.assertEqual(
            tuple(option.value for option in menu.options),
            ("one:auto", "one:manual-alternate"),
        )

        select_interaction = _Interaction(message=navigator.edit_message)
        menu._values = ["one:manual-alternate"]
        await menu.callback(select_interaction)

        returned = select_interaction.response.edits[-1]["view"]
        self.assertIsInstance(returned, RebuildAutoSplitConfirmationView)
        self.assertEqual(returned.index, 0)
        current = sessions.get(session_id)
        assert current.rebuild is not None
        assert current.auto_split_review is not None
        self.assertEqual(
            current.rebuild.selection.selected_examples["one"],
            alternate,
        )
        self.assertEqual(
            current.rebuild.selection.selected_examples["two"],
            sibling_example,
        )
        self.assertEqual(current.rebuild.schedule_summary, before_schedule)
        self.assertEqual(current.auto_split_review.preserve_option_id, "two")
        self.assertEqual(
            current.auto_split_review.manually_overridden_option_ids,
            ("one",),
        )
        self.assertEqual(
            current.auto_split_review.recommended_example_id_map,
            {"one": "one:auto", "two": "two:auto"},
        )
        fields = {
            field.name: field.value
            for field in returned.current_payload().embeds[0].fields
        }
        self.assertIn("manually selected example", fields["Outcome"])
        self.assertEqual(fields["Example"], "manually reviewed replacement")

        review_view = navigator.auto_split_disposition_review_view(index=0)
        self.assertIn("Omit meaning", _button_labels(review_view))
        omit_interaction = _Interaction(message=navigator.edit_message)
        await _button(review_view, "Omit meaning").callback(omit_interaction)

        omitted = sessions.get(session_id)
        assert omitted.rebuild is not None
        assert omitted.auto_split_review is not None
        self.assertEqual(
            omitted.auto_split_review.dispositions[0].disposition,
            AutoSplitSenseDisposition.OMIT,
        )
        self.assertNotIn("one", omitted.rebuild.selection.selected_option_ids)
        self.assertEqual(
            omitted.rebuild.selection.selected_examples["two"],
            sibling_example,
        )
        self.assertEqual(omitted.rebuild.schedule_summary, before_schedule)
        self.assertEqual(omitted.auto_split_review.preserve_option_id, "two")
        self.assertEqual(
            omitted.auto_split_review.manually_overridden_option_ids,
            (),
        )

    async def test_review_picker_returns_to_the_same_sense_after_replacement(
        self,
    ) -> None:
        navigator, sessions, _rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        alternate = SelectiveExampleCandidate(
            "one:manual-alternate",
            "different reviewed sentence",
            "",
            "UNPC",
            "selective-add",
            "corpus",
            "UNPC",
        )
        review_view = navigator.auto_split_disposition_review_view(index=0)
        interaction = _Interaction(message=navigator.edit_message)

        with (
            patch.object(
                DefaultRebuildSplitNavigator,
                "fetch_examples",
                return_value={"one": (alternate,)},
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            await _button(review_view, "Change Example").callback(interaction)

        replacement = navigator.edit_message.edits[-1]["view"]
        menu = _replacement_menu(replacement)
        select_interaction = _Interaction(message=navigator.edit_message)
        menu._values = [alternate.option_id]
        await menu.callback(select_interaction)

        returned = select_interaction.response.edits[-1]["view"]
        self.assertIsInstance(returned, RebuildAutoSplitDispositionReviewView)
        self.assertEqual(returned.index, 0)
        fields = {
            field.name: field.value
            for field in returned.current_payload().embeds[0].fields
        }
        self.assertIn(
            "manually selected example",
            fields["Current outcome"],
        )
        current = sessions.get(session_id)
        assert current.auto_split_review is not None
        self.assertEqual(
            current.auto_split_review.manually_overridden_option_ids,
            ("one",),
        )
        self.assertIn("Keep Suspended", _button_labels(returned))
        self.assertIn("Omit meaning", _button_labels(returned))

    async def test_custom_replacement_is_always_labeled_custom(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        picker = RebuildAutoSplitExampleReplacementView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
            option_id="one",
            index=0,
            return_to_confirmation=False,
        )
        interaction = _Interaction(message=navigator.edit_message)

        await _button(picker, "Custom Example").callback(interaction)

        modal = interaction.response.modals[-1]
        self.assertIsInstance(modal, RebuildAutoSplitCustomExampleModal)
        self.assertEqual(modal.title, "Custom Example — Sense 1")
        self.assertFalse(hasattr(modal, "source_input"))
        modal.sentence_input._value = "a custom rebuild sentence"
        submit = _Interaction(message=navigator.edit_message)
        await modal.on_submit(submit)

        current = sessions.get(session_id)
        assert current.rebuild is not None
        selected = current.rebuild.selection.selected_examples["one"]
        self.assertEqual(selected.source_label, "custom")
        self.assertEqual(selected.example_source, "custom")
        self.assertEqual(selected.example_flag, "")

    async def test_stale_replacement_picker_cannot_overwrite_newer_review(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        alternate = SelectiveExampleCandidate(
            "one:manual-alternate",
            "stale replacement",
            "",
            "UNPC",
            "selective-add",
            "corpus",
            "UNPC",
        )
        review_view = navigator.auto_split_disposition_review_view(index=0)
        interaction = _Interaction(message=navigator.edit_message)
        with (
            patch.object(
                DefaultRebuildSplitNavigator,
                "fetch_examples",
                return_value={"one": (alternate,)},
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            await _button(review_view, "Change Example").callback(interaction)
        replacement = navigator.edit_message.edits[-1]["view"]
        menu = _replacement_menu(replacement)

        current_review = sessions.get(session_id).auto_split_review
        assert current_review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=current_review.revision,
            option_id="one",
        )
        select_interaction = _Interaction(message=navigator.edit_message)
        menu._values = [alternate.option_id]
        await menu.callback(select_interaction)

        self.assertEqual(select_interaction.response.edits, [])
        self.assertIn(
            "stale",
            select_interaction.response.messages[-1]["content"],
        )
        current = sessions.get(session_id)
        assert current.rebuild is not None
        assert current.auto_split_review is not None
        self.assertEqual(
            current.rebuild.selection.selected_examples["one"].option_id,
            "one:auto",
        )
        self.assertEqual(current.auto_split_review.manually_overridden_option_ids, ())

    async def test_replacement_return_race_repairs_to_latest_confirmation(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=True,
            second_active=True,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="two",
        )
        alternate = SelectiveExampleCandidate(
            "one:manual-alternate",
            "race-safe replacement",
            "",
            "UNPC",
            "selective-add",
            "corpus",
            "UNPC",
        )
        confirmation = navigator.auto_split_confirmation_view(index=0)
        open_interaction = _Interaction(message=navigator.edit_message)
        with (
            patch.object(
                DefaultRebuildSplitNavigator,
                "fetch_examples",
                return_value={"one": (alternate,)},
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            await _button(confirmation, "Change Example").callback(
                open_interaction
            )
        replacement = navigator.edit_message.edits[-1]["view"]
        menu = _replacement_menu(replacement)
        select_interaction = _Interaction(message=navigator.edit_message)
        record_return_edit = select_interaction.response.edit_message

        async def mutate_after_return_edit(**kwargs) -> None:
            await record_return_edit(**kwargs)
            current_review = sessions.get(session_id).auto_split_review
            assert current_review is not None
            _set_auto_split_preserve_option(
                rebuild,
                sessions,
                session_id,
                review_revision=current_review.revision,
                option_id="one",
            )

        select_interaction.response.edit_message = mutate_after_return_edit
        menu._values = [alternate.option_id]
        await menu.callback(select_interaction)

        stale_return = select_interaction.response.edits[-1]["view"]
        repaired = navigator.edit_message.edits[-1]["view"]
        current_review = sessions.get(session_id).auto_split_review
        assert current_review is not None
        self.assertIsInstance(stale_return, RebuildAutoSplitConfirmationView)
        self.assertIsInstance(repaired, RebuildAutoSplitConfirmationView)
        self.assertNotIsInstance(repaired, RebuildAutoSplitExampleReplacementView)
        self.assertLess(stale_return.revision, repaired.revision)
        self.assertEqual(repaired.revision, current_review.revision)
        self.assertEqual(current_review.preserve_option_id, "one")
        self.assertTrue(
            await repaired.interaction_check(
                _Interaction(message=navigator.edit_message)
            )
        )

    async def test_wrong_owner_feedback_is_private_in_both_review_stages(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review_view = navigator.auto_split_disposition_review_view()
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation_view = navigator.auto_split_confirmation_view()

        for view in (review_view, confirmation_view):
            interaction = _Interaction(message=navigator.edit_message)
            interaction.user = SimpleNamespace(id=99)

            self.assertFalse(await view.interaction_check(interaction))
            self.assertEqual(
                interaction.response.messages[-1],
                {"content": "Not your session.", "ephemeral": True},
            )

    async def test_unconfirmed_candidate_can_be_activated_for_rebuild(self) -> None:
        navigator, sessions, _rebuild, session_id = _navigator(
            active=True,
            studied=False,
            with_review_candidates=True,
        )
        view = navigator.auto_split_disposition_review_view()
        self.assertEqual(view.index, 1)

        fields = {
            field.name: field.value for field in view.current_payload().embeds[0].fields
        }
        self.assertIn("fallback sentence", fields["Candidate 1"])
        self.assertIn("fallback translation", fields["Candidate 1"])
        self.assertIn("Source: UNPC", fields["Candidate 1"])
        menu = _candidate_menu(view)
        self.assertEqual(menu.options[0].label, "1. fallback sentence")
        self.assertTrue(_button(view, "Resolve 1 Sense First").disabled)
        self.assertNotIn(
            "Confirm & Save Auto-Split",
            tuple(getattr(child, "label", None) for child in view.children),
        )
        interaction = _Interaction()
        menu._values = [menu.options[0].value]
        await menu.callback(interaction)

        current = sessions.get(session_id)
        assert current.auto_split_review is not None
        assert current.rebuild is not None
        self.assertIs(
            current.auto_split_review.dispositions[1].disposition,
            AutoSplitSenseDisposition.ACTIVE,
        )
        self.assertEqual(
            current.rebuild.selection.selected_examples["two"].text,
            "fallback sentence",
        )
        refreshed = interaction.response.edits[-1]["view"]
        self.assertEqual(refreshed.index, 1)
        self.assertIn("All senses resolved", refreshed.current_payload().content)
        self.assertFalse(_button(refreshed, "Review cards").disabled)

    async def test_all_suspended_family_previews_cards_and_preserved_schedule(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=False,
            studied=False,
        )
        view = navigator.auto_split_disposition_review_view(index=0)
        self.assertFalse(_button(view, "Review cards").disabled)
        self.assertIsNotNone(_button(view, "Discard & Choose Manually"))
        self.assertNotIn(
            "Confirm & Save Auto-Split",
            tuple(child.label for child in view.children),
        )
        interaction = _Interaction()

        await _button(view, "Review cards").callback(interaction)

        confirmation = interaction.response.edits[-1]["view"]
        self.assertIsInstance(confirmation, RebuildAutoSplitConfirmationView)
        self.assertIsNotNone(
            _button(confirmation, "Discard & Choose Manually")
        )
        self.assertIsNotNone(
            _button(confirmation, "Confirm & Save Auto-Split")
        )
        self.assertTrue(
            _button(confirmation, "Confirm & Save Auto-Split").disabled
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        self.assertEqual(review.preserve_option_id, "one")
        payload = confirmation.current_payload()
        self.assertIn("Active: 0 · Suspended: 2 · Omitted: 0", payload.content)
        self.assertIn("Existing schedule: Sense 1", payload.content)
        self.assertIn("has no message-level Undo", payload.content)
        self.assertIn("Final sense outcome 1/2", payload.content)
        self.assertIn("Nothing has been saved yet", payload.content)
        self.assertIn("Confirm & Save Auto-Split", payload.content)
        self.assertEqual(len(payload.embeds), 1)
        first = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertEqual(first["Pinyin"], "term")
        self.assertEqual(first["Part of speech"], "noun")
        self.assertEqual(first["Definition"], "meaning 1")
        self.assertIn("created suspended with no example", first["Outcome"])
        self.assertEqual(
            first["Schedule"],
            "This card keeps the existing Anki schedule.",
        )
        page_interaction = _Interaction(message=navigator.edit_message)
        await _button(confirmation, "Next").callback(page_interaction)
        confirmation = page_interaction.response.edits[-1]["view"]
        self.assertFalse(
            _button(confirmation, "Confirm & Save Auto-Split").disabled
        )
        payload = confirmation.current_payload()
        self.assertIn("Final sense outcome 2/2", payload.content)
        self.assertIn("Existing schedule: Sense 1", payload.content)
        self.assertEqual(len(payload.embeds), 1)
        second = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertEqual(
            second["Why no example"],
            "Candidate usage did not match this part of speech.",
        )

    async def test_navigation_race_repairs_to_claimed_loading_state(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(message=navigator.edit_message)
        record_edit = interaction.response.edit_message

        async def claim_during_page_edit(**kwargs) -> None:
            await record_edit(**kwargs)
            rebuild.begin_auto_split_confirmation(
                session_id,
                review.revision,
            )

        interaction.response.edit_message = claim_during_page_edit
        await _button(confirmation, "Next").callback(interaction)

        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertTrue(current.saving)
        self.assertEqual(
            navigator.edit_message.edits[-1]["content"],
            "Saving Auto-Split rebuild...",
        )
        self.assertEqual(
            len(navigator.edit_message.edits[-1]["view"].children),
            0,
        )
        claimed_view = navigator.auto_split_confirmation_view()
        self.assertTrue(all(child.disabled for child in claimed_view.children))
        blocked = _Interaction(message=navigator.edit_message)
        self.assertFalse(await claimed_view.interaction_check(blocked))
        self.assertIn("already being saved", blocked.response.messages[-1]["content"])

    async def test_confirmation_race_restores_new_unresolved_review(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view(index=0)
        interaction = _Interaction(message=navigator.edit_message)
        record_edit = interaction.response.edit_message

        async def publish_unresolved_review_after_edit(**kwargs) -> None:
            await record_edit(**kwargs)
            current = sessions.get(session_id)
            assert current.rebuild is not None
            current_review = current.auto_split_review
            assert current_review is not None
            auto_split_revisions = rebuild.get_selection_with_revisions(session_id)[1:]
            rebuild.apply_auto_split_if_current(
                session_id,
                *auto_split_revisions,
                current.rebuild.selection,
                current_review.provenance,
                (
                    AutoSplitSenseDispositionEntry(
                        "one",
                        AutoSplitSenseDisposition.ACTIVE,
                        None,
                    ),
                    AutoSplitSenseDispositionEntry(
                        "two",
                        AutoSplitSenseDisposition.NEEDS_REVIEW,
                        AutoSplitReasonCode.POS_REJECTED,
                    ),
                ),
            )

        interaction.response.edit_message = publish_unresolved_review_after_edit

        await _button(confirmation, "Next").callback(interaction)

        repaired = navigator.edit_message.edits[-1]
        self.assertIsInstance(
            repaired["view"],
            RebuildAutoSplitDispositionReviewView,
        )
        self.assertIn("unresolved", repaired["content"])

    async def test_stale_review_cannot_preview_an_all_omitted_family(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=False,
            studied=False,
        )
        stale_view = navigator.auto_split_disposition_review_view(index=0)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        rebuild.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="one",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        rebuild.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        latest_view = navigator.auto_split_disposition_review_view(index=0)
        self.assertTrue(_button(latest_view, "Keep a Sense to Continue").disabled)
        self.assertIn(
            "Discard & Choose Manually",
            latest_view.current_payload().content,
        )
        interaction = _Interaction()

        await _button(stale_view, "Review cards").callback(interaction)

        self.assertEqual(interaction.response.edits, [])
        self.assertIn("changed", interaction.response.messages[-1]["content"])

    async def test_studied_family_offers_every_retained_sense_for_schedule(
        self,
    ) -> None:
        navigator, _sessions, _rebuild, _session_id = _navigator(
            active=True,
            studied=True,
        )
        view = navigator.auto_split_disposition_review_view(index=0)
        interaction = _Interaction()

        await _button(view, "Review cards").callback(interaction)

        schedule = interaction.response.edits[-1]["view"]
        self.assertIsInstance(schedule, RebuildScheduleSelectionView)
        menu = next(
            child
            for child in schedule.children
            if isinstance(child, RebuildScheduleSelectMenu)
        )
        self.assertEqual(tuple(option.value for option in menu.options), ("one", "two"))

    async def test_stale_omitted_schedule_choice_restores_latest_review(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=True,
        )
        schedule = navigator.schedule_selection_view()
        menu = next(
            child
            for child in schedule.children
            if isinstance(child, RebuildScheduleSelectMenu)
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        rebuild.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction(message=navigator.edit_message)
        menu._values = ["two"]

        await menu.callback(interaction)

        restored = interaction.response.edits[-1]
        self.assertIn("latest controls", restored["content"])
        self.assertIsInstance(
            restored["view"],
            RebuildAutoSplitDispositionReviewView,
        )
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertEqual(current.preserve_option_id, "")
        self.assertIs(
            current.dispositions[1].disposition,
            AutoSplitSenseDisposition.OMIT,
        )

    async def test_expired_schedule_view_clears_dead_controls(self) -> None:
        navigator, sessions, _rebuild, session_id = _navigator(
            active=True,
            studied=True,
        )
        schedule = navigator.schedule_selection_view()
        menu = next(
            child
            for child in schedule.children
            if isinstance(child, RebuildScheduleSelectMenu)
        )
        sessions.discard(session_id)
        interaction = _Interaction(message=navigator.edit_message)

        self.assertFalse(await schedule.interaction_check(interaction))

        self.assertEqual(
            interaction.response.edits[-1]["content"],
            "This rebuild session is no longer active.",
        )
        self.assertIsNone(interaction.response.edits[-1]["view"])

        callback_interaction = _Interaction(message=navigator.edit_message)
        menu._values = ["one"]
        await menu.callback(callback_interaction)
        self.assertEqual(
            callback_interaction.response.edits[-1]["content"],
            "This rebuild session is no longer active.",
        )
        self.assertIsNone(callback_interaction.response.edits[-1]["view"])

    async def test_schedule_edit_race_repaints_latest_confirmation(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=True,
            second_active=True,
        )
        schedule = navigator.schedule_selection_view()
        menu = next(
            child
            for child in schedule.children
            if isinstance(child, RebuildScheduleSelectMenu)
        )
        interaction = _Interaction(message=navigator.edit_message)
        record_edit = interaction.response.edit_message

        async def choose_newer_owner_after_first_render(**kwargs) -> None:
            await record_edit(**kwargs)
            current = sessions.get(session_id)
            review = current.auto_split_review
            assert review is not None
            rebuild.set_auto_split_preserve_option(
                session_id,
                expected_selection_revision=(
                    current.rebuild_selection_revision
                ),
                expected_review_revision=review.revision,
                option_id="two",
            )

        interaction.response.edit_message = choose_newer_owner_after_first_render
        menu._values = ["one"]

        await menu.callback(interaction)

        first = interaction.response.edits[-1]["view"]
        repaired = navigator.edit_message.edits[-1]
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertIsInstance(first, RebuildAutoSplitConfirmationView)
        self.assertIsInstance(repaired["view"], RebuildAutoSplitConfirmationView)
        self.assertLess(first.revision, repaired["view"].revision)
        self.assertEqual(repaired["view"].revision, current.revision)
        self.assertEqual(current.preserve_option_id, "two")
        self.assertIn("latest controls", repaired["content"])

    async def test_confirmation_forwards_immutable_dispositions_and_exact_counts(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(message=navigator.edit_message)
        summary = SimpleNamespace(candidates=())
        migrate = Mock(return_value=summary)
        payload = confirmation.current_payload()
        active = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertEqual(active["Example"], "reviewed sentence")
        self.assertEqual(active["Translation"], "No translation available.")
        self.assertEqual(active["Source"], "UNPC")
        page_interaction = _Interaction(message=navigator.edit_message)
        await _button(confirmation, "Next").callback(page_interaction)
        confirmation = page_interaction.response.edits[-1]["view"]
        payload = confirmation.current_payload()
        suspended = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertIn("created suspended with no example", suspended["Outcome"])
        begin_confirmation = rebuild.begin_auto_split_confirmation

        def begin_after_acknowledgement(*args):
            self.assertTrue(interaction.response.deferred)
            return begin_confirmation(*args)

        with (
            patch.object(
                rebuild,
                "begin_auto_split_confirmation",
                side_effect=begin_after_acknowledgement,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.SelectiveSenseCallbackGateway",
                return_value=SimpleNamespace(
                    migrate_unsplit_auto_split_selection=migrate,
                ),
            ) as gateway_factory,
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.rebuild.EditRebuildGateway.delete_replaced_note_audio"
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.navigation.DefaultRebuildSplitNavigator.record_auto_split_confirmed"
            ) as recorded,
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.refresh_edit_card_message",
                _noop_refresh,
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        self.assertTrue(interaction.response.deferred)
        self.assertEqual(interaction.response.edits, [])
        self.assertIn("Rebuilding 1 active", interaction.message.edits[0]["content"])
        claimed_dispositions = migrate.call_args.kwargs["dispositions"]
        self.assertEqual(
            tuple(entry.disposition for entry in claimed_dispositions),
            (
                AutoSplitSenseDisposition.ACTIVE,
                AutoSplitSenseDisposition.SUSPEND,
            ),
        )
        self.assertEqual(migrate.call_args.kwargs["preserve_option_id"], "one")
        self.assertEqual(recorded.call_args.kwargs["active_sense_count"], 1)
        self.assertEqual(recorded.call_args.kwargs["suspended_sense_count"], 1)
        self.assertEqual(recorded.call_args.kwargs["omitted_sense_count"], 0)
        callback_context = gateway_factory.call_args.args[1]
        self.assertEqual(callback_context.request_id, "confirm-1")
        self.assertEqual(
            callback_context.operation_name,
            "auto_split_rebuild_confirmation",
        )
        self.assertIsNone(sessions.get(session_id).auto_split_review)
        self.assertIsNone(sessions.get(session_id).rebuild)

    async def test_stale_rebuild_confirmation_is_rejected_before_write(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        rebuild.set_auto_split_abstention_disposition(
            session_id,
            revision=current.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction(message=navigator.edit_message)

        with patch(
            "anki_builder_app.interfaces.discord.edit_callbacks.selective_sense.SelectiveSenseCallbackGateway.migrate_unsplit_auto_split_selection"
        ) as migrate:
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        migrate.assert_not_called()
        self.assertTrue(interaction.response.deferred)
        self.assertIn("stale", interaction.followup.messages[-1]["content"])

    async def test_failed_acknowledgement_never_claims_or_rebuilds(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(
            message=navigator.edit_message,
            defer_error=RuntimeError("Discord unavailable"),
        )

        with (
            patch.object(
                rebuild,
                "begin_auto_split_confirmation",
                wraps=rebuild.begin_auto_split_confirmation,
            ) as begin,
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.selective_sense.SelectiveSenseCallbackGateway.migrate_unsplit_auto_split_selection"
            ) as migrate,
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.LOGGER.exception"
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        begin.assert_not_called()
        migrate.assert_not_called()
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        self.assertFalse(review.saving)
        self.assertIn("Nothing was saved", interaction.message.edits[-1]["content"])
        self.assertIs(interaction.message.edits[-1]["view"], confirmation)

    async def test_compensated_rebuild_retry_uses_a_fresh_operation_identity(
        self,
    ) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        summary = SimpleNamespace(candidates=())
        migrate = Mock(side_effect=[RuntimeError("compensated"), summary])

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.SelectiveSenseCallbackGateway",
                return_value=SimpleNamespace(
                    migrate_unsplit_auto_split_selection=migrate,
                ),
            ) as gateway_factory,
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.rebuild.EditRebuildGateway.delete_replaced_note_audio"
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.refresh_edit_card_message",
                _noop_refresh,
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                _Interaction(
                    message=navigator.edit_message,
                    interaction_id="attempt-1",
                )
            )
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                _Interaction(
                    message=navigator.edit_message,
                    interaction_id="attempt-2",
                )
            )

        self.assertEqual(migrate.call_count, 2)
        self.assertEqual(
            [call.args[1].request_id for call in gateway_factory.call_args_list],
            ["attempt-1", "attempt-2"],
        )

    async def test_post_commit_media_failure_never_reenables_confirmation(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(message=navigator.edit_message)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.selective_sense.SelectiveSenseCallbackGateway.migrate_unsplit_auto_split_selection",
                return_value=SimpleNamespace(candidates=()),
            ),
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.rebuild.EditRebuildGateway.delete_replaced_note_audio",
                side_effect=RuntimeError("cleanup unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.refresh_edit_card_message",
                _noop_refresh,
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        self.assertIsNone(sessions.get(session_id).auto_split_review)
        self.assertIsNone(sessions.get(session_id).rebuild)
        self.assertFalse(
            any(
                isinstance(edit.get("view"), RebuildAutoSplitConfirmationView)
                for edit in interaction.message.edits
            )
        )

    async def test_base_recovery_required_revokes_rebuild_confirmation(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(message=navigator.edit_message)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.edit_callbacks.selective_sense.SelectiveSenseCallbackGateway.migrate_unsplit_auto_split_selection",
                side_effect=MutationRecoveryRequiredError(None),
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        self.assertIsNone(sessions.get(session_id).auto_split_review)
        self.assertIsNone(sessions.get(session_id).rebuild)
        self.assertIn("requires recovery", interaction.message.edits[-1]["content"])
        self.assertIsNone(interaction.message.edits[-1]["view"])
        self.assertNotIn("private detail", interaction.message.edits[-1]["content"])

    async def test_blocked_prewrite_sync_revokes_rebuild_confirmation(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        interaction = _Interaction(message=navigator.edit_message)
        error = PreWriteSyncBlockedError(
            PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code="full_sync_required",
            )
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.SelectiveSenseCallbackGateway",
                return_value=SimpleNamespace(
                    migrate_unsplit_auto_split_selection=Mock(side_effect=error),
                ),
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        self.assertIsNone(sessions.get(session_id).auto_split_review)
        self.assertIsNone(sessions.get(session_id).rebuild)
        final = interaction.message.edits[-1]
        self.assertIn("Nothing was saved", final["content"])
        self.assertIn("preserve unsynced changes", final["content"])
        self.assertIn("download-only recovery", final["content"])
        self.assertIsNone(final["view"])

    async def test_retryable_prewrite_sync_restores_rebuild_confirmation(self) -> None:
        navigator, sessions, rebuild, session_id = _navigator(
            active=True,
            studied=False,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        _set_auto_split_preserve_option(
            rebuild,
            sessions,
            session_id,
            review_revision=review.revision,
            option_id="one",
        )
        confirmation = navigator.auto_split_confirmation_view()
        page_interaction = _Interaction(message=navigator.edit_message)
        await _button(confirmation, "Next").callback(page_interaction)
        confirmation = page_interaction.response.edits[-1]["view"]
        interaction = _Interaction(message=navigator.edit_message)
        error = PreWriteSyncRetryableError(
            PreWriteSyncOutcome(PreWriteSyncState.RETRYABLE_FAILURE)
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.auto_split_review.SelectiveSenseCallbackGateway",
                return_value=SimpleNamespace(
                    migrate_unsplit_auto_split_selection=Mock(side_effect=error),
                ),
            ),
        ):
            await _button(confirmation, "Confirm & Save Auto-Split").callback(
                interaction
            )

        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertFalse(current.saving)
        restored = interaction.message.edits[-1]
        self.assertIn("Nothing was saved", restored["content"])
        self.assertIn("Final sense outcome 2/2", restored["content"])
        self.assertIs(restored["view"], confirmation)


class _Container:
    def __call__(self, values):
        del values
        return DisplayRequest()

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is MutationExecutor:
            return InlineWorkExecutor()
        raise KeyError(dependency)


class _Presenter:
    def add_cards_summary(self, summary) -> DiscordMessagePayload:
        del summary
        return DiscordMessagePayload(content="saved")


class _Interaction:
    def __init__(
        self,
        *,
        message=None,
        interaction_id="confirm-1",
        defer_error: Exception | None = None,
    ) -> None:
        self.id = interaction_id
        self.user = SimpleNamespace(id=42)
        self.response = _Response(defer_error=defer_error)
        self.message = message or _Message()
        self.followup = _Followup()


class _Response:
    def __init__(self, *, defer_error: Exception | None = None) -> None:
        self.edits = []
        self.messages = []
        self.modals = []
        self.deferred = False
        self.defer_error = defer_error

    async def defer(self) -> None:
        if self.defer_error is not None:
            raise self.defer_error
        self.deferred = True

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(self, content, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})

    async def send_modal(self, modal) -> None:
        self.modals.append(modal)


class _Message:
    def __init__(self) -> None:
        self.edits = []

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)


class _Followup:
    def __init__(self) -> None:
        self.messages = []

    async def send(self, content=None, **kwargs) -> None:
        self.messages.append({"content": content, **kwargs})


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


async def _noop_refresh(*args, **kwargs) -> None:
    del args, kwargs


def _set_auto_split_preserve_option(
    rebuild: RebuildSessionService,
    sessions: EditSessionService,
    session_id: str,
    *,
    review_revision: int,
    option_id: str,
):
    source = sessions.get(session_id)
    return rebuild.set_auto_split_preserve_option(
        session_id,
        expected_selection_revision=source.rebuild_selection_revision,
        expected_review_revision=review_revision,
        option_id=option_id,
    )


def _button(view, label):
    return next(child for child in view.children if child.label == label)


def _candidate_menu(view) -> AutoSplitCandidateMenu:
    return next(
        child
        for child in view.children
        if isinstance(child, AutoSplitCandidateMenu)
    )


def _replacement_menu(view) -> AutoSplitExampleReplacementMenu:
    return next(
        child
        for child in view.children
        if isinstance(child, AutoSplitExampleReplacementMenu)
    )


def _button_labels(view) -> tuple[str | None, ...]:
    return tuple(getattr(child, "label", None) for child in view.children)


def _navigator(
    *,
    active: bool,
    studied: bool,
    with_review_candidates: bool = False,
    second_active: bool = False,
) -> tuple[
    DefaultRebuildSplitNavigator,
    EditSessionService,
    RebuildSessionService,
    str,
]:
    store = EditSessionStore(id_factory=lambda: "rebuild")
    sessions = EditSessionService(store)
    rebuild = RebuildSessionService(store)
    session_id = sessions.create(_state(), user_id=42, guild_id=None)
    preview = _preview()
    candidate = SelectiveExampleCandidate(
        "one:auto",
        "reviewed sentence",
        "",
        "UNPC",
        "auto-split",
        "corpus",
        "UNPC",
    )
    second_candidate = SelectiveExampleCandidate(
        "two:auto",
        "sibling reviewed sentence",
        "sibling translation",
        "UNPC",
        "auto-split",
        "corpus",
        "UNPC",
    )
    selected_ids = tuple(
        option_id
        for option_id, selected in (
            ("one", active),
            ("two", second_active),
        )
        if selected
    )
    selected_candidates = tuple(
        (option_id, selected_candidate)
        for option_id, selected_candidate, selected in (
            ("one", candidate, active),
            ("two", second_candidate, second_active),
        )
        if selected
    )
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=selected_ids,
        example_groups=tuple(
            (option_id, (selected_candidate,))
            for option_id, selected_candidate in selected_candidates
        ),
        chosen_examples=selected_candidates,
        pronunciation_selections=tuple(
            (option_id, "term") for option_id in selected_ids
        ),
    )
    rebuild.set_selection(
        session_id,
        RebuildSelectionState(
            "term",
            CardScheduleSummary(1, (1,), studied),
            selection,
        ),
    )
    dispositions = (
        AutoSplitSenseDispositionEntry(
            "one",
            (
                AutoSplitSenseDisposition.ACTIVE
                if active
                else AutoSplitSenseDisposition.SUSPEND
            ),
            None if active else AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
        ),
        AutoSplitSenseDispositionEntry(
            "two",
            (
                AutoSplitSenseDisposition.ACTIVE
                if second_active
                else AutoSplitSenseDisposition.NEEDS_REVIEW
                if with_review_candidates
                else AutoSplitSenseDisposition.SUSPEND
            ),
            None if second_active else AutoSplitReasonCode.POS_REJECTED,
        ),
    )
    review_candidates = (
        (
            AutoSplitReviewCandidateOption(
                "two",
                SelectiveExampleCandidate(
                    "two:auto-review:1",
                    "fallback sentence",
                    "fallback translation",
                    "UNPC",
                    "auto-split",
                    "corpus",
                    "UNPC",
                ),
                AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
            ),
        )
        if with_review_candidates
        else ()
    )
    auto_split_revisions = rebuild.get_selection_with_revisions(session_id)[1:]
    rebuild.apply_auto_split_if_current(
        session_id,
        *auto_split_revisions,
        selection,
        AutoSplitReviewProvenance(
            "policy",
            "model",
            "digest",
            "analyzer",
            "artifact",
            "corpus",
            int(active) + int(second_active),
            2 - int(active) - int(second_active),
        ),
        dispositions,
        review_candidates,
    )
    message = _Message()
    navigator = DefaultRebuildSplitNavigator(
        session_id,
        message,
        sessions,
        rebuild,
        DiscordEditCallbackScope(
            container=_Container(),
            context=DiscordRequestContext(
                user_id=42,
                guild_id=None,
                profile_id="profile",
            ),
        ),
        _Presenter(),
        SimpleNamespace(),
    )
    return navigator, sessions, rebuild, session_id


def _state() -> NoteEditState:
    return NoteEditState(1, "base", "revision", {}, "profile", "template")


def _preview() -> SelectiveAddPreview:
    return SelectiveAddPreview(
        "term",
        "term",
        "term",
        "",
        "term",
        (),
        (),
        "",
        (),
        (),
        "",
        (_option("one", 1), _option("two", 2)),
        language_pack_id="chinese",
        card_template_id="template",
    )


def _option(option_id: str, sense_index: int) -> SelectiveSenseOption:
    base_note_key = build_base_note_key(
        trad="term",
        simp="",
        pos_key="noun",
        pinyin="term",
    )
    return SelectiveSenseOption(
        option_id,
        0,
        sense_index,
        "noun",
        "noun",
        f"meaning {sense_index}",
        "dictionary",
        "term",
        (),
        base_note_key,
        build_sense_note_key(base_note_key, sense_index),
    )


if __name__ == "__main__":
    unittest.main()
