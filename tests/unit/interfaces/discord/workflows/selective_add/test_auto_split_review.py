from __future__ import annotations

from tests.helpers.discord_display import DisplayRequest, ChineseDisplayFormatter

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch, sentinel

from anki_builder_app.concurrency.execution import MutationExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig
from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
    AutoSplitReviewProvenance,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationRecoveryRequiredError,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
    SelectiveSenseSelection,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import (
    SelectiveAddSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.interfaces.discord.presentation.budget import (
    TARGET_TOTAL_EMBED_CHARS,
    fit_discord_payload,
    payload_embed_char_count,
)
from anki_builder_app.interfaces.discord.workflows.auto_split_dispositions import (
    AutoSplitCandidateMenu,
    AutoSplitExampleReplacementMenu,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review import (
    SelectiveAutoSplitConfirmationView,
    SelectiveAutoSplitCustomExampleModal,
    SelectiveAutoSplitDispositionReviewView,
    SelectiveAutoSplitExampleReplacementView,
)
from tests.helpers.discord_callbacks import InlineWorkExecutor


class SelectiveAutoSplitDispositionReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_unmatched_feedback_can_be_omitted_then_cleared_to_manual(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        container = _Container()
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=container,
            context=_context(),
            manual_view_factory=_manual_view,
            index=1,
        )

        payload = view.current_payload()
        self.assertIn("nothing has been saved yet", payload.content)
        self.assertIn("Review cards", payload.content)
        self.assertIn("All senses resolved", payload.content)
        self.assertIn(
            "No corpus sentence matched this sense.",
            tuple(field.value for field in payload.embeds[0].fields),
        )

        matched_view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=container,
            context=_context(),
            manual_view_factory=_manual_view,
            index=0,
        )
        matched = matched_view.current_payload()
        matched_fields = {
            field.name: field.value for field in matched.embeds[0].fields
        }
        self.assertEqual(matched_fields["Reviewed example"], "reviewed sentence")
        self.assertEqual(matched_fields["Source"], "UNPC")
        self.assertNotIn("Translation", matched_fields)
        self.assertIn(
            "unavailable for confirmed matches",
            matched_fields["Current outcome"],
        )
        self.assertNotIn("Keep Suspended", _button_labels(matched_view))
        self.assertNotIn("Omit meaning", _button_labels(matched_view))

        omit_interaction = _Interaction()
        await _button(view, "Omit meaning").callback(omit_interaction)
        updated_view = omit_interaction.response.edits[-1]["view"]
        self.assertIsInstance(updated_view, SelectiveAutoSplitDispositionReviewView)
        self.assertIn("will not get a card", updated_view.current_payload().content)
        self.assertEqual(
            sessions.get(session_id).auto_split_review.dispositions[1].disposition,
            AutoSplitSenseDisposition.OMIT,
        )

        manual_interaction = _Interaction()
        await _button(updated_view, "Discard & Choose Manually").callback(
            manual_interaction
        )
        current = sessions.get(session_id)
        self.assertIsNone(current.auto_split_review)
        self.assertEqual(current.selection.selected_option_ids, ())
        self.assertIn("discarded", manual_interaction.response.edits[-1]["content"])

    async def test_unconfirmed_candidate_is_previewed_activated_and_reversible(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True, with_review_candidates=True)
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        self.assertEqual(view.index, 1)

        fields = {field.name: field.value for field in view.current_payload().embeds[0].fields}
        self.assertIn("fallback sentence one", fields["Candidate 1"])
        self.assertIn("fallback translation one", fields["Candidate 1"])
        self.assertIn("Source: UNPC", fields["Candidate 1"])
        self.assertIn("ExampleSource: corpus", fields["Candidate 1"])
        self.assertIn("could not confirm", fields["Candidate 1"])
        self.assertIn("fallback sentence two", fields["Candidate 2"])
        menu = _candidate_menu(view)
        self.assertEqual(
            tuple(option.label for option in menu.options),
            (
                "1. fallback sentence one",
                "2. fallback sentence two",
            ),
        )
        self.assertNotIn(
            "Use This Candidate",
            tuple(getattr(child, "label", None) for child in view.children),
        )
        self.assertNotIn(
            "Next Candidate",
            tuple(getattr(child, "label", None) for child in view.children),
        )
        self.assertTrue(_button(view, "Resolve 1 Sense First").disabled)
        self.assertNotIn(
            "Confirm & Save Auto-Split",
            tuple(getattr(child, "label", None) for child in view.children),
        )

        use_interaction = _Interaction()
        menu._values = [menu.options[1].value]
        await menu.callback(use_interaction)
        selected_view = use_interaction.response.edits[-1]["view"]
        current = sessions.get(session_id)
        assert current.auto_split_review is not None
        self.assertIs(
            current.auto_split_review.dispositions[1].disposition,
            AutoSplitSenseDisposition.ACTIVE,
        )
        self.assertEqual(
            current.selection.selected_examples["two"].text,
            "fallback sentence two",
        )
        selected_fields = {
            field.name: field.value
            for field in selected_view.current_payload().embeds[0].fields
        }
        self.assertIn(
            "fallback sentence two",
            selected_fields["Candidate 2 — selected"],
        )
        self.assertNotIn("Selected example", selected_fields)
        self.assertIn("All senses resolved", selected_view.current_payload().content)
        self.assertEqual(selected_view.index, 1)
        self.assertFalse(_button(selected_view, "Review cards").disabled)

        suspend_interaction = _Interaction()
        await _button(selected_view, "Keep Suspended").callback(suspend_interaction)
        restored = sessions.get(session_id)
        assert restored.auto_split_review is not None
        self.assertIs(
            restored.auto_split_review.dispositions[1].disposition,
            AutoSplitSenseDisposition.SUSPEND,
        )
        self.assertNotIn("two", restored.selection.selected_option_ids)

    async def test_instructions_match_the_current_unresolved_controls(self) -> None:
        sessions, session_id = _review_session(
            active=True,
            needs_review_option_ids=("two",),
            suppress_review_candidates=True,
        )
        unresolved = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        self.assertEqual(unresolved.index, 1)
        self.assertIn(
            "No review candidates are available",
            unresolved.current_payload().content,
        )

        resolved = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            index=0,
        )
        self.assertIn(
            "Use Previous or Next",
            resolved.current_payload().content,
        )
        self.assertNotIn(
            "Choose a candidate",
            resolved.current_payload().content,
        )

    async def test_all_omitted_guidance_names_the_recovery_controls(self) -> None:
        sessions, session_id = _review_session(active=False)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        for option_id in ("one", "two"):
            review = sessions.set_auto_split_abstention_disposition(
                session_id,
                revision=review.revision,
                option_id=option_id,
                disposition=AutoSplitSenseDisposition.OMIT,
            )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )

        payload = view.current_payload()

        self.assertIn("All senses are omitted", payload.content)
        self.assertIn("choose Keep Suspended", payload.content)
        self.assertIn("Discard & Choose Manually", payload.content)
        self.assertNotIn("Review cards opens", payload.content)
        self.assertTrue(_button(view, "Keep a Sense to Continue").disabled)

    async def test_candidate_budget_never_shortens_a_displayed_sentence(
        self,
    ) -> None:
        sentences = tuple(
            f"{index}:" + character * 498
            for index, character in enumerate("ABCDE", 1)
        )
        sessions, session_id = _review_session(
            active=True,
            with_review_candidates=True,
            review_candidate_texts=sentences,
            review_candidate_translations=("T" * 1_000,) * 5,
        )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )

        payload = view.current_payload()
        fitted = fit_discord_payload(payload)
        fields = {
            field.name: field.value for field in fitted.embeds[0].fields
        }

        self.assertLessEqual(
            payload_embed_char_count(payload),
            TARGET_TOTAL_EMBED_CHARS,
        )
        for index, sentence in enumerate(sentences, 1):
            self.assertEqual(
                fields[f"Candidate {index}"].splitlines()[0],
                sentence,
            )
        menu = _candidate_menu(view)
        self.assertEqual(len(menu.options), 5)
        self.assertEqual(menu.options[-1].value, "two:auto-review:5")

    async def test_candidate_selection_wraps_to_next_unresolved_sense(self) -> None:
        sessions, session_id = _review_session(
            active=False,
            option_count=3,
            needs_review_option_ids=("one", "sense-3"),
        )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            index=2,
        )
        menu = _candidate_menu(view)
        interaction = _Interaction()
        menu._values = [menu.options[0].value]

        await menu.callback(interaction)

        wrapped = interaction.response.edits[-1]["view"]
        self.assertEqual(wrapped.index, 0)
        self.assertIn("Resolve 1 Sense First", _button_labels(wrapped))

        final_interaction = _Interaction()
        await _button(wrapped, "Keep Suspended").callback(final_interaction)
        resolved = final_interaction.response.edits[-1]["view"]
        self.assertEqual(resolved.index, 0)
        self.assertIn("All senses resolved", resolved.current_payload().content)
        self.assertFalse(_button(resolved, "Review cards").disabled)

    async def test_sibling_sentence_is_explained_but_not_selectable(self) -> None:
        sessions, session_id = _review_session(
            active=True,
            with_review_candidates=True,
            review_candidate_texts=(
                "reviewed sentence",
                " Reviewed sentence ",
            ),
        )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )

        self.assertFalse(
            any(
                isinstance(child, AutoSplitCandidateMenu)
                for child in view.children
            )
        )
        payload = view.current_payload()
        fields = {
            field.name: field.value
            for field in payload.embeds[0].fields
        }
        self.assertTrue(
            any("already used by Sense 1" in name for name in fields)
        )
        self.assertIn(
            "Every displayed candidate is already used",
            payload.content,
        )
        self.assertTrue(_button(view, "Resolve 1 Sense First").disabled)

    async def test_all_suspended_reaches_exact_second_confirmation(self) -> None:
        sessions, session_id = _review_session(active=False)
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        self.assertFalse(_button(view, "Review cards").disabled)
        self.assertNotIn(
            "Confirm & Save Auto-Split",
            tuple(child.label for child in view.children),
        )

        interaction = _Interaction()
        await _button(view, "Review cards").callback(interaction)

        confirmation = interaction.response.edits[-1]["view"]
        self.assertIsInstance(confirmation, SelectiveAutoSplitConfirmationView)
        self.assertIsNotNone(
            _button(confirmation, "Confirm & Save Auto-Split")
        )
        self.assertTrue(
            _button(confirmation, "Confirm & Save Auto-Split").disabled
        )
        for index in range(1, 3):
            payload = confirmation.current_payload()
            self.assertIn("Active: 0 · Suspended: 2 · Omitted: 0", payload.content)
            self.assertIn(f"Final sense outcome {index}/2", payload.content)
            self.assertIn("Nothing has been saved yet", payload.content)
            self.assertIn("Confirm & Save Auto-Split", payload.content)
            self.assertEqual(len(payload.embeds), 1)
            fields = {
                field.name: field.value for field in payload.embeds[0].fields
            }
            self.assertEqual(fields["Pinyin"], "term")
            self.assertEqual(fields["Part of speech"], "noun")
            self.assertEqual(fields["Definition"], f"meaning {index}")
            self.assertIn("created suspended with no example", fields["Outcome"])
            self.assertEqual(
                fields["Why no example"],
                "No corpus sentence matched this sense.",
            )
            if index == 1:
                self.assertTrue(_button(confirmation, "Previous").disabled)
                page_interaction = _Interaction()
                await _button(confirmation, "Next").callback(page_interaction)
                confirmation = page_interaction.response.edits[-1]["view"]
            else:
                self.assertTrue(_button(confirmation, "Next").disabled)
                self.assertFalse(
                    _button(confirmation, "Confirm & Save Auto-Split").disabled
                )

    async def test_confirmation_previews_exact_active_and_suspended_cards(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        interaction = _Interaction()

        await _button(view, "Review cards").callback(interaction)

        confirmation = interaction.response.edits[-1]["view"]
        self.assertIn("Discard & Choose Manually", _button_labels(confirmation))
        payload = confirmation.current_payload()
        self.assertIn("Active: 1 · Suspended: 1 · Omitted: 0", payload.content)
        active = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertEqual(active["Pinyin"], "term")
        self.assertEqual(active["Part of speech"], "noun")
        self.assertEqual(active["Definition"], "meaning 1")
        self.assertIn("enter review", active["Outcome"])
        self.assertEqual(active["Example"], "reviewed sentence")
        self.assertEqual(active["Translation"], "No translation available.")
        self.assertEqual(active["Source"], "UNPC")
        page_interaction = _Interaction()
        await _button(confirmation, "Next").callback(page_interaction)
        confirmation = page_interaction.response.edits[-1]["view"]
        payload = confirmation.current_payload()
        self.assertEqual(len(payload.embeds), 1)
        suspended = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertIn("created suspended with no example", suspended["Outcome"])
        self.assertEqual(
            suspended["Why no example"],
            "No corpus sentence matched this sense.",
        )

    async def test_change_example_replaces_only_one_sense_and_returns_to_review(
        self,
    ) -> None:
        sessions, session_id = _review_session(
            active=True,
            with_review_candidates=True,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        review = sessions.select_auto_split_review_candidate(
            session_id,
            revision=review.revision,
            option_id="two",
            example_id="two:auto-review:1",
        )
        before = sessions.get(session_id)
        sibling_example = before.selection.selected_examples["two"]
        sibling_candidates = before.selection.examples_by_option["two"]
        dispositions = review.dispositions
        recommended_examples = review.recommended_example_ids
        replacement = SelectiveExampleCandidate(
            "one:replacement",
            "manually reviewed replacement",
            "manual replacement translation",
            "UNPC",
            "selective-example",
            "corpus",
            "UNPC",
        )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            index=0,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.fetch_examples_for_request",
                return_value={"one": (replacement,)},
            ) as fetch_examples,
        ):
            await _button(view, "Change Example").callback(interaction)

        fetch_examples.assert_called_once()
        self.assertEqual(fetch_examples.call_args.args[3], ("one",))
        picker = interaction.message.edits[-1]["view"]
        self.assertIsInstance(picker, SelectiveAutoSplitExampleReplacementView)
        self.assertIn(
            "Only this sense's example will change",
            picker.current_payload().content,
        )
        menu = _replacement_menu(picker)
        self.assertEqual(
            tuple(option.value for option in menu.options),
            ("one:auto", replacement.option_id),
        )
        choose_interaction = _Interaction()
        menu._values = [replacement.option_id]

        await menu.callback(choose_interaction)

        returned = choose_interaction.response.edits[-1]["view"]
        self.assertIsInstance(returned, SelectiveAutoSplitDispositionReviewView)
        self.assertEqual(returned.index, 0)
        current = sessions.get(session_id)
        current_review = current.auto_split_review
        assert current_review is not None
        self.assertEqual(
            current.selection.selected_examples["one"],
            replacement,
        )
        self.assertEqual(
            current.selection.selected_examples["two"],
            sibling_example,
        )
        self.assertEqual(
            current.selection.examples_by_option["two"],
            sibling_candidates,
        )
        self.assertEqual(current_review.dispositions, dispositions)
        self.assertEqual(
            current_review.recommended_example_ids,
            recommended_examples,
        )
        self.assertEqual(
            current_review.manually_overridden_option_ids,
            ("one",),
        )
        self.assertIn("Keep Suspended", _button_labels(returned))
        self.assertIn("Omit meaning", _button_labels(returned))
        fields = {
            field.name: field.value
            for field in returned.current_payload().embeds[0].fields
        }
        self.assertEqual(fields["Manual example"], replacement.text)
        self.assertIn("manually selected example", fields["Current outcome"])

        suspend_interaction = _Interaction()
        await _button(returned, "Keep Suspended").callback(suspend_interaction)

        suspended = sessions.get(session_id)
        suspended_review = suspended.auto_split_review
        assert suspended_review is not None
        self.assertEqual(
            suspended_review.dispositions[0].disposition,
            AutoSplitSenseDisposition.SUSPEND,
        )
        self.assertNotIn("one", suspended.selection.selected_option_ids)
        self.assertEqual(
            suspended.selection.selected_examples["two"],
            sibling_example,
        )
        self.assertEqual(suspended_review.manually_overridden_option_ids, ())

    async def test_custom_replacement_is_always_labeled_custom(self) -> None:
        sessions, session_id = _review_session(active=True)
        source = sessions.get(session_id)
        review = source.auto_split_review
        assert review is not None
        picker = SelectiveAutoSplitExampleReplacementView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            option_id="one",
            index=0,
            return_to_confirmation=False,
        )
        interaction = _Interaction()

        await _button(picker, "Custom Example").callback(interaction)

        modal = interaction.response.modals[-1]
        self.assertIsInstance(modal, SelectiveAutoSplitCustomExampleModal)
        self.assertEqual(modal.title, "Custom Example — Sense 1")
        self.assertFalse(hasattr(modal, "source_input"))
        modal.sentence_input._value = "a custom sentence"
        submit = _Interaction()
        await modal.on_submit(submit)

        selected = sessions.get(session_id).selection.selected_examples["one"]
        self.assertEqual(selected.source_label, "custom")
        self.assertEqual(selected.example_source, "custom")
        self.assertEqual(selected.example_flag, "")

    async def test_stale_replacement_picker_repaints_latest_review(self) -> None:
        sessions, session_id = _review_session(active=True)
        source = sessions.get(session_id)
        review = source.auto_split_review
        assert review is not None
        picker = SelectiveAutoSplitExampleReplacementView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            option_id="one",
            index=0,
            return_to_confirmation=False,
        )
        latest = sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction()

        self.assertFalse(await picker.interaction_check(interaction))

        self.assertIn("stale", interaction.response.messages[-1]["content"])
        repainted = interaction.message.edits[-1]["view"]
        self.assertIsInstance(repainted, SelectiveAutoSplitDispositionReviewView)
        self.assertEqual(repainted.revision, latest.revision)
        self.assertIn("Omitted: 1", repainted.current_payload().embeds[0].fields[-1].value)

    async def test_stale_replacement_selection_repaints_latest_confirmation(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        source = sessions.get(session_id)
        review = source.auto_split_review
        assert review is not None
        picker = SelectiveAutoSplitExampleReplacementView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            option_id="one",
            index=0,
            return_to_confirmation=True,
        )
        latest = sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction()

        await picker.select_example(interaction, "one:auto")

        self.assertIn("stale", interaction.response.messages[-1]["content"])
        repainted = interaction.message.edits[-1]["view"]
        self.assertIsInstance(repainted, SelectiveAutoSplitConfirmationView)
        self.assertEqual(repainted.revision, latest.revision)
        self.assertTrue(repainted.children)

    async def test_stale_custom_example_modal_repaints_latest_confirmation(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        source = sessions.get(session_id)
        review = source.auto_split_review
        assert review is not None
        original = source.selection.selected_examples["one"]
        modal = SelectiveAutoSplitCustomExampleModal(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            expected_selection_revision=source.selection_revision,
            expected_review_revision=review.revision,
            option_id="one",
            index=0,
            return_to_confirmation=True,
        )
        modal.sentence_input._value = "stale custom sentence"
        latest = sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction()

        await modal.on_submit(interaction)

        self.assertIn("stale", interaction.response.messages[-1]["content"])
        self.assertEqual(
            sessions.get(session_id).selection.selected_examples["one"],
            original,
        )
        repainted = interaction.message.edits[-1]["view"]
        self.assertIsInstance(repainted, SelectiveAutoSplitConfirmationView)
        self.assertEqual(repainted.revision, latest.revision)
        self.assertTrue(repainted.children)

    async def test_change_example_from_confirmation_returns_to_same_page(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        replacement = SelectiveExampleCandidate(
            "one:confirmation-replacement",
            "confirmation replacement",
            "",
            "UNPC",
            "selective-example",
            "corpus",
            "UNPC",
        )
        confirmation = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            index=0,
        )
        open_interaction = _Interaction()
        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.fetch_examples_for_request",
                return_value={"one": (replacement,)},
            ),
        ):
            await _button(confirmation, "Change Example").callback(
                open_interaction
            )
        picker = open_interaction.message.edits[-1]["view"]
        menu = _replacement_menu(picker)
        menu._values = [replacement.option_id]
        choose_interaction = _Interaction()

        await menu.callback(choose_interaction)

        returned = choose_interaction.response.edits[-1]["view"]
        self.assertIsInstance(returned, SelectiveAutoSplitConfirmationView)
        self.assertEqual(returned.index, 0)
        fields = {
            field.name: field.value
            for field in returned.current_payload().embeds[0].fields
        }
        self.assertEqual(fields["Example"], replacement.text)
        self.assertIn("manually selected example", fields["Outcome"])

    async def test_replacement_return_race_repairs_stale_confirmation_controls(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        source = sessions.get(session_id)
        review = source.auto_split_review
        assert review is not None
        replacement = SelectiveExampleCandidate(
            "one:racing-replacement",
            "replacement selected before a concurrent save",
            "",
            "UNPC",
            "selective-example",
            "corpus",
            "UNPC",
        )
        review = sessions.publish_auto_split_example_candidates(
            session_id,
            expected_selection_revision=source.selection_revision,
            expected_review_revision=review.revision,
            option_id="one",
            candidates=(replacement,),
        )
        picker = SelectiveAutoSplitExampleReplacementView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            option_id="one",
            index=0,
            return_to_confirmation=True,
        )
        menu = _replacement_menu(picker)
        menu._values = [replacement.option_id]
        interaction = _Interaction()
        record_return_edit = interaction.response.edit_message

        async def claim_save_after_return_edit(**kwargs) -> None:
            await record_return_edit(**kwargs)
            latest = sessions.get(session_id).auto_split_review
            assert latest is not None
            sessions.begin_auto_split_confirmation(
                session_id,
                latest.revision,
            )

        interaction.response.edit_message = claim_save_after_return_edit

        await menu.callback(interaction)

        stale_return = interaction.response.edits[-1]["view"]
        self.assertIsInstance(stale_return, SelectiveAutoSplitConfirmationView)
        repaired = interaction.message.edits[-1]
        self.assertEqual(repaired["content"], "Saving Auto-Split cards...")
        self.assertNotIsInstance(
            repaired["view"],
            SelectiveAutoSplitExampleReplacementView,
        )
        self.assertNotIsInstance(
            repaired["view"],
            SelectiveAutoSplitConfirmationView,
        )
        self.assertEqual(tuple(repaired["view"].children), ())
        latest = sessions.get(session_id).auto_split_review
        assert latest is not None
        self.assertTrue(latest.saving)

    async def test_change_example_discards_stale_lookup_results(self) -> None:
        sessions, session_id = _review_session(active=True)
        before = sessions.get(session_id)
        original = before.selection.selected_examples["one"]
        replacement = SelectiveExampleCandidate(
            "one:stale-replacement",
            "stale replacement must not publish",
            "",
            "UNPC",
            "selective-example",
            "corpus",
            "UNPC",
        )
        view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            index=0,
        )
        interaction = _Interaction()

        async def mutate_while_loading(function, /, *args, **kwargs):
            review = sessions.get(session_id).auto_split_review
            assert review is not None
            sessions.set_auto_split_abstention_disposition(
                session_id,
                revision=review.revision,
                option_id="two",
                disposition=AutoSplitSenseDisposition.OMIT,
            )
            return function(*args, **kwargs)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                mutate_while_loading,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.fetch_examples_for_request",
                return_value={"one": (replacement,)},
            ),
        ):
            await _button(view, "Change Example").callback(interaction)

        current = sessions.get(session_id)
        current_review = current.auto_split_review
        assert current_review is not None
        self.assertEqual(current.selection.selected_examples["one"], original)
        self.assertNotIn(
            replacement.option_id,
            tuple(
                candidate.option_id
                for candidate in current.selection.examples_by_option["one"]
            ),
        )
        self.assertEqual(current_review.manually_overridden_option_ids, ())
        self.assertIs(
            current_review.dispositions[1].disposition,
            AutoSplitSenseDisposition.OMIT,
        )
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            SelectiveAutoSplitDispositionReviewView,
        )
        self.assertIn(
            "stale candidates were discarded",
            interaction.followup.messages[-1]["content"],
        )

    async def test_confirmation_explicitly_marks_omitted_sense(self) -> None:
        sessions, session_id = _review_session(active=True)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        review = sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        confirmation = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
            index=1,
        )

        payload = confirmation.current_payload()

        self.assertIn("Active: 1 · Suspended: 0 · Omitted: 1", payload.content)
        self.assertIn("Final sense outcome 2/2", payload.content)
        omitted = {field.name: field.value for field in payload.embeds[0].fields}
        self.assertEqual(
            omitted["Outcome"],
            "Omitted — no card will be created for this sense.",
        )
        self.assertNotIn("Example", omitted)

    async def test_confirmation_paginates_every_sense_beyond_embed_limit(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True, option_count=11)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        confirmation = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        seen_definitions = []

        for index in range(11):
            payload = confirmation.current_payload()
            self.assertEqual(len(payload.embeds), 1)
            self.assertIn(f"Final sense outcome {index + 1}/11", payload.content)
            fields = {
                field.name: field.value for field in payload.embeds[0].fields
            }
            seen_definitions.append(fields["Definition"])
            self.assertIsNotNone(
                _button(confirmation, "Confirm & Save Auto-Split")
            )
            if index < 10:
                interaction = _Interaction()
                await _button(confirmation, "Next").callback(interaction)
                confirmation = interaction.response.edits[-1]["view"]

        self.assertEqual(
            seen_definitions,
            [f"meaning {index}" for index in range(1, 12)],
        )
        self.assertTrue(_button(confirmation, "Next").disabled)
        interaction = _Interaction()
        await _button(confirmation, "Previous").callback(interaction)
        previous = interaction.response.edits[-1]["view"]
        self.assertIn(
            "Final sense outcome 10/11",
            previous.current_payload().content,
        )

    async def test_navigation_race_repairs_to_claimed_loading_state(self) -> None:
        sessions, session_id = _review_session(active=True)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        confirmation = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()
        record_edit = interaction.response.edit_message

        async def claim_during_page_edit(**kwargs) -> None:
            await record_edit(**kwargs)
            sessions.begin_auto_split_confirmation(
                session_id,
                review.revision,
            )

        interaction.response.edit_message = claim_during_page_edit
        await _button(confirmation, "Next").callback(interaction)

        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertTrue(current.saving)
        self.assertEqual(
            interaction.message.edits[-1]["content"],
            "Saving Auto-Split cards...",
        )
        self.assertEqual(
            len(interaction.message.edits[-1]["view"].children),
            0,
        )
        claimed_view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        self.assertTrue(all(child.disabled for child in claimed_view.children))
        blocked = _Interaction()
        self.assertFalse(await claimed_view.interaction_check(blocked))
        self.assertIn("already being saved", blocked.response.messages[-1]["content"])

    async def test_navigation_revision_race_repaints_unresolved_review(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        confirmation = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()
        record_edit = interaction.response.edit_message

        async def change_review_during_page_edit(**kwargs) -> None:
            await record_edit(**kwargs)
            current = sessions.get(session_id)
            current_review = current.auto_split_review
            assert current_review is not None
            sessions.apply_auto_split_if_current(
                session_id,
                current.selection_revision,
                current.auto_split_review_revision,
                current.selection,
                current_review.provenance,
                tuple(
                    replace(
                        entry,
                        disposition=AutoSplitSenseDisposition.NEEDS_REVIEW,
                    )
                    if entry.option_id == "two"
                    else entry
                    for entry in current_review.dispositions
                ),
            )

        interaction.response.edit_message = change_review_during_page_edit

        await _button(confirmation, "Next").callback(interaction)

        latest = sessions.get(session_id).auto_split_review
        assert latest is not None
        repainted = interaction.message.edits[-1]["view"]
        self.assertIsInstance(repainted, SelectiveAutoSplitDispositionReviewView)
        self.assertEqual(repainted.revision, latest.revision)
        self.assertEqual(repainted.index, 1)
        self.assertTrue(repainted.children)
        self.assertIn("Needs review", repainted.current_payload().embeds[0].fields[1].value)

    async def test_stale_review_cannot_preview_an_all_omitted_family(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=False)
        stale_view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="one",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=review.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        latest_view = SelectiveAutoSplitDispositionReviewView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
        )
        self.assertTrue(_button(latest_view, "Keep a Sense to Continue").disabled)
        interaction = _Interaction()

        await _button(stale_view, "Review cards").callback(interaction)

        self.assertEqual(interaction.response.edits, [])
        self.assertIn("changed", interaction.response.messages[-1]["content"])

    async def test_confirmation_persists_claimed_dispositions_and_records_counts(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        interaction = _Interaction()
        begin_confirmation = sessions.begin_auto_split_confirmation

        def begin_after_acknowledgement(*args):
            self.assertTrue(interaction.response.deferred)
            return begin_confirmation(*args)

        with (
            patch.object(
                sessions,
                "begin_auto_split_confirmation",
                side_effect=begin_after_acknowledgement,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.send_add_cards_summary_with_actions",
                _noop_send_summary,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.AutoSplitReviewCallbackGateway.record_confirmed"
            ) as record_confirmed,
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        self.assertTrue(interaction.response.deferred)
        self.assertEqual(interaction.response.edits, [])
        self.assertIn("Adding 1 active", interaction.message.edits[0]["content"])
        self.assertEqual(upsert.call_args.args[4], current.dispositions)
        self.assertEqual(
            record_confirmed.call_args.kwargs["active_sense_count"],
            1,
        )
        self.assertEqual(
            record_confirmed.call_args.kwargs["suspended_sense_count"],
            1,
        )
        self.assertEqual(
            record_confirmed.call_args.kwargs["omitted_sense_count"],
            0,
        )
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)

    async def test_stale_confirmation_is_rejected_before_write(self) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        sessions.set_auto_split_abstention_disposition(
            session_id,
            revision=current.revision,
            option_id="two",
            disposition=AutoSplitSenseDisposition.OMIT,
        )
        interaction = _Interaction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request"
        ) as upsert:
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        upsert.assert_not_called()
        self.assertTrue(interaction.response.deferred)
        self.assertIn("stale", interaction.followup.messages[-1]["content"])

    async def test_failed_acknowledgement_never_claims_or_writes(self) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        interaction = _Interaction(defer_error=RuntimeError("Discord unavailable"))

        with (
            patch.object(
                sessions,
                "begin_auto_split_confirmation",
                wraps=sessions.begin_auto_split_confirmation,
            ) as begin,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request"
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.LOGGER.exception"
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        begin.assert_not_called()
        upsert.assert_not_called()
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        self.assertFalse(review.saving)
        self.assertIn("Nothing was saved", interaction.message.edits[-1]["content"])
        self.assertIs(interaction.message.edits[-1]["view"], view)

    async def test_post_commit_summary_failure_never_reenables_confirmation(self) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.send_add_cards_summary_with_actions",
                side_effect=RuntimeError("Discord unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.AutoSplitReviewCallbackGateway.record_confirmed"
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.LOGGER.exception"
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        upsert.assert_called_once()
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        self.assertFalse(
            any(
                isinstance(edit.get("view"), SelectiveAutoSplitConfirmationView)
                for edit in interaction.message.edits
            )
        )
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )

    async def test_new_to_existing_drift_clears_auto_split_and_refreshes_manual(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id)
        review = current.auto_split_review
        assert review is not None
        refreshed = replace(current.selection.preview, usage_notes="refreshed")
        initial_entry = SelectiveCardStateEntry(
            note_key="term|term|noun|term|sense|1",
            label="Noun sense 1",
            card_state=SelectiveCardState.NEW,
            option_id="one",
        )
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.upsert_auto_split_for_request",
                side_effect=SelectiveCardStateDriftError(
                    initial_entry,
                    "an existing note",
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        upsert.assert_called_once()
        refresh.assert_called_once()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIsNone(current.auto_split_review)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("review the refreshed manual selection", final["content"])
        self.assertIsNotNone(final["view"])

    async def test_remote_conflict_refreshes_authoritative_manual_preview(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id)
        review = current.auto_split_review
        assert review is not None
        refreshed = replace(current.selection.preview, usage_notes="authoritative")
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.upsert_auto_split_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.send_add_cards_summary_with_actions"
            ) as summary,
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        upsert.assert_called_once()
        refresh.assert_called_once()
        summary.assert_not_called()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIsNone(current.auto_split_review)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("did not survive Anki sync", final["content"])
        self.assertIn("authoritative Anki state", final["content"])
        self.assertIsNotNone(final["view"])

    async def test_remote_conflict_redraw_failure_expires_auto_split_session_even_when_cleanup_raises(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id)
        review = current.auto_split_review
        assert review is not None
        refreshed = replace(current.selection.preview, usage_notes="authoritative")
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()
        interaction.message.edit = AsyncMock(
            side_effect=(
                None,
                RuntimeError("refreshed Auto-Split redraw failed"),
            )
        )
        original_discard = sessions.discard

        def discard_then_raise(target_session_id):
            original_discard(target_session_id)
            raise RuntimeError("session cleanup acknowledgement failed")

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.upsert_auto_split_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
            patch.object(
                sessions,
                "discard",
                side_effect=discard_then_raise,
            ) as discard,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.LOGGER.exception"
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(
                interaction
            )

        refresh.assert_called_once()
        self.assertEqual(interaction.message.edit.await_count, 2)
        discard.assert_called_once_with(session_id)
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        deliver_terminal.assert_awaited_once()
        terminal = deliver_terminal.await_args.args[1]
        self.assertIn("did not survive Anki sync", terminal)
        self.assertIn("required manual save controls", terminal)
        self.assertIn("run `/addcards` again", terminal)
        self.assertIn("Nothing will be retried automatically", terminal)

    async def test_postcommit_finalization_failure_still_delivers_no_retry_status(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        review = sessions.get(session_id).auto_split_review
        assert review is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=review.revision,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.upsert_auto_split_for_request",
                return_value=object(),
            ) as upsert,
            patch.object(
                sessions,
                "finish_auto_split_confirmation",
                side_effect=RuntimeError("session store unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.send_add_cards_summary_with_actions",
                _noop_send_summary,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.AutoSplitReviewCallbackGateway.record_confirmed"
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_review.LOGGER.exception"
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        upsert.assert_called_once()
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "could not be finalized. Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )

    async def test_base_recovery_required_revokes_confirmation_without_retry(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request",
                side_effect=MutationRecoveryRequiredError(None),
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        self.assertIn("requires recovery", interaction.message.edits[-1]["content"])
        self.assertIsNone(interaction.message.edits[-1]["view"])
        self.assertNotIn("private detail", interaction.message.edits[-1]["content"])

    async def test_blocked_prewrite_sync_revokes_confirmation_and_reports_no_save(
        self,
    ) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
        )
        interaction = _Interaction()
        error = PreWriteSyncBlockedError(
            PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code="full_sync_required",
            )
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request",
                side_effect=error,
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        final = interaction.message.edits[-1]
        self.assertIn("Nothing was saved", final["content"])
        self.assertIn("preserve unsynced changes", final["content"])
        self.assertIn("download-only recovery", final["content"])
        self.assertIsNone(final["view"])

    async def test_retryable_prewrite_sync_restores_exact_confirmation(self) -> None:
        sessions, session_id = _review_session(active=True)
        current = sessions.get(session_id).auto_split_review
        assert current is not None
        view = SelectiveAutoSplitConfirmationView(
            session_id,
            sessions=sessions,
            container=_Container(),
            context=_context(),
            manual_view_factory=_manual_view,
            revision=current.revision,
            index=1,
        )
        interaction = _Interaction()
        error = PreWriteSyncRetryableError(
            PreWriteSyncOutcome(PreWriteSyncState.RETRYABLE_FAILURE)
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.asyncio.to_thread",
                _immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review.upsert_auto_split_for_request",
                side_effect=error,
            ),
        ):
            await _button(view, "Confirm & Save Auto-Split").callback(interaction)

        review = sessions.get(session_id).auto_split_review
        assert review is not None
        self.assertFalse(review.saving)
        restored = interaction.message.edits[-1]
        self.assertIn("Nothing was saved", restored["content"])
        self.assertIn("Final sense outcome 2/2", restored["content"])
        self.assertIs(restored["view"], view)


class _Container:
    def __call__(self, context):
        return DisplayRequest()

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency in {MutationExecutor, LookupExecutor}:
            return InlineWorkExecutor()
        if dependency is DiscordMessagePresenter:
            return object()
        if dependency is AutoSplitExposurePolicy:
            return AutoSplitExposurePolicy(
                SenseAutoSplitConfig(False, frozenset(), "", Path("/hanlp")),
                INITIAL_AUTO_SPLIT_POLICY_RELEASE,
            )
        raise KeyError(dependency)


def _manual_view():
    return SimpleNamespace()


class _Interaction:
    def __init__(self, *, defer_error: Exception | None = None) -> None:
        self.id = 9001
        self.user = SimpleNamespace(id=42)
        self.response = _Response(defer_error=defer_error)
        self.message = _Message()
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


async def _noop_send_summary(*args, **kwargs) -> None:
    del args, kwargs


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


def _context() -> DiscordRequestContext:
    return DiscordRequestContext(
        user_id=42,
        guild_id=None,
        profile_id="profile",
    )


def _review_session(
    *,
    active: bool,
    option_count: int = 2,
    with_review_candidates: bool = False,
    needs_review_option_ids: tuple[str, ...] = (),
    review_candidate_texts: tuple[str, ...] | None = None,
    review_candidate_translations: tuple[str, ...] | None = None,
    suppress_review_candidates: bool = False,
) -> tuple[SelectiveAddSessionService, str]:
    preview = _preview(option_count=option_count)
    candidate = SelectiveExampleCandidate(
        "one:auto",
        "reviewed sentence",
        "",
        "UNPC",
        "auto-split",
        "corpus",
        "UNPC",
    )
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=(("one",) if active else ()),
        example_groups=(("one", (candidate,)),) if active else (),
        chosen_examples=(("one", candidate),) if active else (),
        pronunciation_selections=(("one", "term"),) if active else (),
    )
    unresolved_option_ids = set(needs_review_option_ids)
    if with_review_candidates:
        unresolved_option_ids.add("two")
    dispositions = tuple(
        AutoSplitSenseDispositionEntry(
            option.option_id,
            (
                AutoSplitSenseDisposition.ACTIVE
                if active and index == 0
                else (
                    AutoSplitSenseDisposition.NEEDS_REVIEW
                    if option.option_id in unresolved_option_ids
                    else AutoSplitSenseDisposition.SUSPEND
                )
            ),
            (
                None
                if active and index == 0
                else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
            ),
        )
        for index, option in enumerate(preview.options)
    )
    store = EditSessionStore(id_factory=lambda: "selective")
    sessions = SelectiveAddSessionService(store)
    if not selection.preview.profile_id:
        selection = selection.with_preview(
            replace(selection.preview, profile_id="profile-selective")
        )
    session_id = sessions.create(
        selection,
        user_id=42,
        guild_id=None,
    )
    review_candidates_list: list[AutoSplitReviewCandidateOption] = []
    for option in preview.options:
        option_id = option.option_id
        if (
            option_id not in unresolved_option_ids
            or suppress_review_candidates
        ):
            continue
        labels = ("one", "two")
        candidate_texts = (
            review_candidate_texts
            if option_id == "two" and review_candidate_texts is not None
            else tuple(
                f"fallback sentence {label}"
                if option_id == "two"
                else f"fallback {option_id} sentence {label}"
                for label in labels
            )
        )
        for index, text in enumerate(candidate_texts, 1):
            label = labels[index - 1] if index <= len(labels) else str(index)
            translation = (
                review_candidate_translations[index - 1]
                if option_id == "two"
                and review_candidate_translations is not None
                else f"fallback translation {label}"
                if option_id == "two"
                else f"fallback {option_id} translation {label}"
            )
            review_candidates_list.append(
                AutoSplitReviewCandidateOption(
                    option_id,
                    SelectiveExampleCandidate(
                        f"{option_id}:auto-review:{index}",
                        text,
                        translation,
                        "UNPC",
                        "auto-split",
                        "corpus",
                        "UNPC",
                    ),
                    AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                )
            )
    review_candidates = tuple(review_candidates_list)
    auto_split_source = sessions.get(session_id)
    sessions.apply_auto_split_if_current(
        session_id,
        auto_split_source.selection_revision,
        auto_split_source.auto_split_review_revision,
        selection,
        AutoSplitReviewProvenance(
            "policy",
            "model",
            "digest",
            "analyzer",
            "artifact",
            "corpus",
            1 if active else 0,
            option_count - 1 if active else option_count,
        ),
        dispositions,
        review_candidates,
    )
    return sessions, session_id


def _preview(*, option_count: int = 2) -> SelectiveAddPreview:
    option_ids = ("one", "two", *(f"sense-{index}" for index in range(3, 12)))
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
        tuple(
            _option(option_ids[index], index + 1)
            for index in range(option_count)
        ),
        language_pack_id="chinese",
        card_template_id="template",
    )


def _option(option_id: str, sense_index: int) -> SelectiveSenseOption:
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
        "base",
        f"base:s{sense_index}",
    )


if __name__ == "__main__":
    unittest.main()
