"""Focused tests for the selective-add sense-selection view."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposurePolicy,
    AutoSplitExposureReason,
    AutoSplitExposureState,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveBundleDefinitionOverride,
    SelectiveCardState,
    SelectiveCardStateSnapshot,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.sense_selection import (
    SenseSelectionMenu,
    SenseSelectionView,
)
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    OPTION_ID,
    SPLIT_NOTE_KEY,
    SelectiveViewContainer,
    buttons_by_label,
    card_entry,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction


ENABLED_AUTO_SPLIT = AutoSplitExposureDecision(AutoSplitExposureState.ENABLED)
HIDDEN_AUTO_SPLIT = AutoSplitExposureDecision(
    AutoSplitExposureState.HIDDEN,
    AutoSplitExposureReason.FEATURE_DISABLED,
)
EXISTING_ADD_EXPOSURE = AutoSplitExposureDecision(
    AutoSplitExposureState.DISABLED,
    AutoSplitExposureReason.EXISTING_ADD_FAMILY,
    "Review Auto-Split supports new families only. Update existing split senses "
    "manually, or use `/edit` → `Rebuild Card` → `Split by meaning` for an "
    "unsplit family.",
)


class SenseSelectionViewTests(unittest.TestCase):
    """Auto-select must not operate on any already-existing family."""

    def test_manual_chooser_has_no_nested_auto_split_button(self) -> None:
        view = _view(selective_preview())

        self.assertNotIn("Review Auto-Split", buttons_by_label(view))

    def test_hidden_exposure_removes_auto_select(self) -> None:
        view = _view(
            selective_preview(),
            exposure_decision=HIDDEN_AUTO_SPLIT,
        )

        self.assertNotIn("Review Auto-Split", buttons_by_label(view))

    def test_manual_sense_selection_remains_available_at_either_difficulty(self) -> None:
        preview = selective_preview()
        second = replace(
            preview.options[0], option_id="second", sense_index=2,
            definition="a second meaning", note_key="second-key",
        )
        preview = replace(
            preview, language_pack_id="chinese",
            options=(*preview.options, second),
        )
        container = SelectiveViewContainer()
        container.exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(
                True, frozenset({123}), "http://ollama", Path("/hanlp"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            ),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )
        for difficulty in ("beginner", "advanced", "beginner"):
            with self.subTest(difficulty=difficulty):
                sessions, session_id = store_selection(
                    replace(preview, example_difficulty=difficulty),
                )
                view = SenseSelectionView(
                    session_id, sessions=sessions, container=container,
                    context=selective_context(), preview_view_factory=lambda: object(),
                )
                self.assertEqual(
                    "Review Auto-Split" in buttons_by_label(view),
                    False,
                )
                self.assertIn("Continue", buttons_by_label(view))
                self.assertTrue(any(isinstance(child, SenseSelectionMenu) for child in view.children))
                self.assertNotIn("Review Auto-Split", view.current_payload().content)

    def test_custom_line_senses_remain_in_manual_picker(self) -> None:
        preview = selective_preview()
        first = replace(
            preview.options[0],
            option_id="b0:custom:s1",
            sense_index=1,
            definition="to be in motion",
            note_key=f"{BASE_NOTE_KEY}:custom:1",
        )
        second = replace(
            first,
            option_id="b0:custom:s2",
            sense_index=2,
            definition="of a computer, to run",
            note_key=f"{BASE_NOTE_KEY}:custom:2",
        )
        preview = replace(
            preview,
            options=(first, second),
            bundle_definition_overrides=(
                SelectiveBundleDefinitionOverride(
                    0,
                    DefinitionOverride(
                        "to be in motion\nof a computer, to run",
                        part_of_speech="Verb",
                    ),
                ),
            ),
        )

        view = _view(preview)
        menu = next(
            child
            for child in view.children
            if isinstance(child, SenseSelectionMenu)
        )

        self.assertEqual(
            tuple(option.value for option in menu.options),
            ("b0:custom:s1", "b0:custom:s2"),
        )
        self.assertNotIn("Review Auto-Split", buttons_by_label(view))

    def test_back_returns_to_add_preview_without_discarding_state(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID,),
        )
        from anki_builder_app.interfaces.discord.workflows.selective_add.preview import SelectiveAddPreviewView
        restored_view = SelectiveAddPreviewView(
            session_id, sessions=sessions, container=SelectiveViewContainer(), context=selective_context(),
        )
        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(
                exposure_decision=ENABLED_AUTO_SPLIT
            ),
            context=selective_context(),
            preview_view_factory=lambda: restored_view,
        )
        interaction = FakeDiscordInteraction()

        asyncio.run(
            buttons_by_label(view)["Back to Add Cards"].callback(interaction)
        )

        self.assertIs(sessions.get(session_id).selection.preview, preview)
        restored = interaction.response.edits[-1]["view"]
        self.assertIs(restored, restored_view)
        self.assertIn("choose examples", interaction.response.edits[-1]["content"])

    def test_existing_split_sibling_retains_manual_selection(self) -> None:
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                card_entry(
                    SPLIT_NOTE_KEY,
                    SelectiveCardState.NEW,
                    option_id="b0:s1",
                ),
                card_entry(
                    f"{SPLIT_NOTE_KEY}:orphan",
                    SelectiveCardState.EXISTING_SUSPENDED,
                    is_target=False,
                    blocks_direct_write=True,
                ),
            )
        )

        view = _view(
            selective_preview(snapshot=snapshot),
            exposure_decision=EXISTING_ADD_EXPOSURE,
        )

        self.assertNotIn("Review Auto-Split", buttons_by_label(view))
        self.assertIn("Continue", buttons_by_label(view))

    def test_disjoint_unsplit_family_is_not_offered_as_a_split_target(self) -> None:
        preview = selective_preview()
        verb = replace(
            preview.options[0],
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
        )
        noun_base = BASE_NOTE_KEY.replace("|verb|", "|noun|")
        noun = replace(
            preview.options[0],
            option_id="b1:s1",
            bundle_index=1,
            pos_key="noun",
            pos_label="Noun",
            base_note_key=noun_base,
            note_key=f"{noun_base}|sense|1",
        )
        preview = replace(
            preview,
            options=(verb, noun),
            card_state_snapshot=SelectiveCardStateSnapshot(
                split_cards=(
                    card_entry(
                        SPLIT_NOTE_KEY,
                        SelectiveCardState.EXISTING_SUSPENDED,
                        option_id=OPTION_ID,
                    ),
                ),
                unsplit_cards=(
                    card_entry(
                        noun_base,
                        SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                ),
            ),
        )

        view = _view(preview)
        menu = next(
            child
            for child in view.children
            if isinstance(child, SenseSelectionMenu)
        )

        self.assertEqual([option.value for option in menu.options], [OPTION_ID])
        self.assertTrue(view.next_page.disabled)

    def test_cross_page_selections_keep_definitions_in_labels_and_summary(
        self,
    ) -> None:
        first = selective_preview().options[0]
        options = tuple(
            replace(
                first,
                option_id=f"b0:s{index}",
                sense_index=index,
                definition=f"definition {index}",
                note_key=f"{BASE_NOTE_KEY}:sense:{index}",
            )
            for index in range(1, 27)
        )
        preview = replace(selective_preview(), options=options)
        selected_ids = (options[0].option_id, options[-1].option_id)
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=selected_ids,
        )
        sessions.update(session_id, lambda selection: replace(selection, page=1))

        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
            preview_view_factory=lambda: object(),
        )
        menu = next(
            child
            for child in view.children
            if isinstance(child, SenseSelectionMenu)
        )
        fields = {
            field.name: field.value
            for field in view.current_payload().embeds[0].fields
        }

        self.assertEqual(len(menu.options), 1)
        self.assertEqual(
            menu.options[0].label,
            "New · Verb 26 · definition 26",
        )
        self.assertTrue(menu.options[0].default)
        self.assertEqual(
            fields["Selected Senses"],
            "Verb sense 1: definition 1\nVerb sense 26: definition 26",
        )

    def test_selection_callback_refreshes_selected_definition(self) -> None:
        first = selective_preview().options[0]
        second = replace(
            first,
            option_id="b0:s2",
            sense_index=2,
            definition="of a computer, to run",
            note_key=f"{BASE_NOTE_KEY}:sense:2",
        )
        preview = replace(selective_preview(), options=(first, second))
        sessions, session_id = store_selection(preview)
        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
            preview_view_factory=lambda: object(),
        )
        menu = next(
            child
            for child in view.children
            if isinstance(child, SenseSelectionMenu)
        )
        menu._values = [second.option_id]
        interaction = FakeDiscordInteraction()

        asyncio.run(menu.callback(interaction))

        refreshed = interaction.response.edits[-1]["view"]
        refreshed_menu = next(
            child
            for child in refreshed.children
            if isinstance(child, SenseSelectionMenu)
        )
        selected = next(option for option in refreshed_menu.options if option.default)
        fields = {
            field.name: field.value
            for field in refreshed.current_payload().embeds[0].fields
        }
        self.assertEqual(
            selected.label,
            "New · Verb 2 · of a computer, to run",
        )
        self.assertEqual(
            fields["Selected Senses"],
            "Verb sense 2: of a computer, to run",
        )


class SenseSelectionAsyncRaceTests(unittest.TestCase):
    def test_continue_discards_examples_when_manual_selection_changes(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID,),
        )
        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
            preview_view_factory=lambda: object(),
        )
        candidate = _candidate()
        newer = None

        def fetch(*args, **kwargs):
            nonlocal newer
            del args, kwargs
            newer = sessions.update(
                session_id,
                lambda selection: SelectiveSenseSelection(
                    selection.preview,
                ),
            )
            return {OPTION_ID: (candidate,)}

        interaction = FakeDiscordInteraction()
        with (
            patch(
                "asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "sense_selection.fetch_examples_for_request",
                side_effect=fetch,
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Continue"].callback(interaction)
            )

        current = sessions.get(session_id)
        self.assertIs(current.selection, newer)
        self.assertEqual(current.selection.selected_option_ids, ())
        self.assertNotIn(
            candidate,
            current.selection.examples_by_option.get(OPTION_ID, ()),
        )
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent[-1]["content"],
            (
                "This selection changed or expired. Use the current controls."
            ),
        )


    def test_older_continue_cannot_repaint_over_newer_example_view(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID,),
        )
        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
            preview_view_factory=lambda: object(),
        )
        candidate = _candidate()
        interaction = FakeDiscordInteraction()
        newer_view = object()

        def fetch(*args, **kwargs):
            del args, kwargs
            sessions.update(
                session_id,
                lambda selection: selection.begin_examples(
                    {OPTION_ID: (candidate,)}
                ),
            )
            interaction.message.edits.append({"view": newer_view})
            return {OPTION_ID: (candidate,)}

        with (
            patch(
                "asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "sense_selection.fetch_examples_for_request",
                side_effect=fetch,
            ),
        ):
            asyncio.run(buttons_by_label(view)["Continue"].callback(interaction))

        self.assertIs(interaction.message.edits[-1]["view"], newer_view)
        self.assertEqual(len(interaction.message.edits), 1)



    def test_continue_claim_rejects_cancel_until_completion(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(
            preview,
            selected_option_ids=(OPTION_ID,),
        )
        view = SenseSelectionView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
            preview_view_factory=lambda: object(),
        )
        interaction = FakeDiscordInteraction()

        def fetch(*args, **kwargs):
            del args, kwargs
            from anki_builder_app.interfaces.discord.edit_sessions.models import SelectiveAddRefreshInProgressError
            with self.assertRaises(SelectiveAddRefreshInProgressError):
                sessions.discard(session_id)
            return {OPTION_ID: (_candidate(),)}

        with (
            patch(
                "asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "sense_selection.fetch_examples_for_request",
                side_effect=fetch,
            ),
        ):
            asyncio.run(buttons_by_label(view)["Continue"].callback(interaction))

        self.assertIsNotNone(interaction.message.edits[-1]["view"])
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertEqual(interaction.followup.sent, [])


class ContinueAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_continue_is_private_and_starts_only_one_lookup(self):
        from anki_builder_app.concurrency.lookup import LookupExecutor
        from tests.helpers.example_translations import HeldExecutor
        executor = HeldExecutor()
        class Container(SelectiveViewContainer):
            def get(self, dependency):
                return executor if dependency is LookupExecutor else super().get(dependency)
        sessions, session_id = store_selection(selective_preview(), selected_option_ids=(OPTION_ID,))
        view = SenseSelectionView(session_id, sessions=sessions, container=Container(), context=selective_context(), preview_view_factory=lambda: object())
        interaction = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.sense_selection.fetch_examples_for_request", return_value={OPTION_ID: (_candidate(),)}):
            first = asyncio.create_task(buttons_by_label(view)["Continue"].callback(interaction))
            try:
                await executor.started.wait()
                duplicate = FakeDiscordInteraction()
                await buttons_by_label(view)["Continue"].callback(duplicate)
                self.assertTrue(duplicate.response.sent_messages[0]["ephemeral"])
                self.assertIn("busy", duplicate.response.sent_messages[0]["content"])
                self.assertEqual(len(executor.users), 1)
            finally:
                executor.release.set()
                await first
        self.assertFalse(sessions.get(session_id).refreshing)
        self.assertTrue(view.is_finished())


def _candidate() -> SelectiveExampleCandidate:
    return SelectiveExampleCandidate(
        f"{OPTION_ID}:candidate",
        "reviewed example",
        "",
        "Reviewed",
        "auto-split",
        "reviewed",
        "AUTO",
    )


def _view(
    preview,
    *,
    exposure_decision: AutoSplitExposureDecision = ENABLED_AUTO_SPLIT,
) -> SenseSelectionView:
    sessions, session_id = store_selection(preview)
    return SenseSelectionView(
        session_id,
        sessions=sessions,
        container=SelectiveViewContainer(exposure_decision=exposure_decision),
        context=selective_context(),
        preview_view_factory=lambda: object(),
    )


if __name__ == "__main__":
    unittest.main()
