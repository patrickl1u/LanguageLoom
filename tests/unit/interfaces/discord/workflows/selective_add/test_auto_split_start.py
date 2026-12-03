"""Revision-safe Auto-Split entry from the initial preview."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from anki_builder_app.content.auto_split.models import AutoSplitProposalStatus
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposureState,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
)
from tests.helpers.selective_add_views import (
    OPTION_ID,
    SelectiveViewContainer,
    buttons_by_label,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction


from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)

ENABLED_AUTO_SPLIT = AutoSplitExposureDecision(AutoSplitExposureState.ENABLED)


class AutoSplitStartTests(unittest.TestCase):
    def test_double_click_starts_one_review_and_rejects_intruders(self):
        from anki_builder_app.concurrency.execution import ProviderExecutor

        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        result = _auto_split_result(preview)

        async def exercise():
            started, release = asyncio.Event(), asyncio.Event()

            class WaitingProvider:
                calls = 0

                async def run(self, *args, **kwargs):
                    self.calls += 1
                    started.set()
                    await release.wait()
                    return result

            provider = WaitingProvider()

            class Container(SelectiveViewContainer):
                def get(self, dependency):
                    return (
                        provider
                        if dependency is ProviderExecutor
                        else super().get(dependency)
                    )

            view = SelectiveAddPreviewView(
                session_id,
                sessions=sessions,
                container=Container(exposure_decision=ENABLED_AUTO_SPLIT),
                context=selective_context(),
            )
            button = buttons_by_label(view)["Auto-Split"]
            intruder = FakeDiscordInteraction(user_id=999)
            await button.callback(intruder)
            self.assertEqual(provider.calls, 0)
            self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
            first = FakeDiscordInteraction()
            task = asyncio.create_task(button.callback(first))
            try:
                await asyncio.wait_for(started.wait(), timeout=1)
                duplicate = FakeDiscordInteraction()
                await button.callback(duplicate)
                self.assertEqual(provider.calls, 1)
                self.assertTrue(duplicate.response.sent_messages[-1]["ephemeral"])
            finally:
                release.set()
                await asyncio.wait_for(task, timeout=1)
            self.assertIsNotNone(sessions.get(session_id).auto_split_review)

        asyncio.run(exercise())

    def test_access_failure_restores_initial_preview_with_private_feedback(self):
        from anki_builder_app.content.auto_split.models import AutoSplitReasonCode
        from dataclasses import replace

        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
        )
        before = sessions.get(session_id).selection
        result = _auto_split_result(preview)
        result = replace(
            result,
            proposal_status=AutoSplitProposalStatus.FAILED,
            selection=None,
            dispositions=(),
            provenance=replace(
                result.provenance,
                abstention_reason_codes=(AutoSplitReasonCode.NOT_ALLOWED.value,),
            ),
        )
        interaction = FakeDiscordInteraction()
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.AutoSplitReviewCallbackGateway.propose",
            return_value=result,
        ):
            asyncio.run(buttons_by_label(view)["Auto-Split"].callback(interaction))
        self.assertIs(sessions.get(session_id).selection, before)
        self.assertIn(
            "Auto-Split", buttons_by_label(interaction.message.edits[-1]["view"])
        )
        self.assertEqual(
            interaction.followup.sent[-1],
            {
                "content": "Auto-Split is unavailable for this account. Nothing was changed.",
                "ephemeral": True,
            },
        )

    def test_auto_split_does_not_replace_newer_manual_selection(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
        )
        result = _auto_split_result(preview)
        newer = None

        def propose(*args, **kwargs):
            nonlocal newer
            del args, kwargs
            newer = sessions.update(
                session_id,
                lambda selection: selection.with_page_selection(
                    (OPTION_ID,),
                    (OPTION_ID,),
                ),
            )
            return result

        interaction = FakeDiscordInteraction()
        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.AutoSplitReviewCallbackGateway.propose",
                side_effect=propose,
            ),
        ):
            asyncio.run(buttons_by_label(view)["Auto-Split"].callback(interaction))

        current = sessions.get(session_id)
        self.assertIs(current.selection, newer)
        self.assertEqual(current.selection.selected_option_ids, (OPTION_ID,))
        self.assertIsNone(current.auto_split_review)
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent[-1]["content"],
            (
                "The sense selection changed while Auto-Split was reviewing it. "
                "The stale recommendation was discarded."
            ),
        )

    def test_older_auto_split_cannot_repaint_over_newer_review(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
        )
        result = _auto_split_result(preview)
        interaction = FakeDiscordInteraction()
        newer_view = object()

        def propose(*args, **kwargs):
            del args, kwargs
            assert result.selection is not None
            auto_split_source = sessions.get(session_id)
            sessions.apply_auto_split_if_current(
                session_id,
                auto_split_source.selection_revision,
                auto_split_source.auto_split_review_revision,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
            interaction.message.edits.append({"view": newer_view})
            return result

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.AutoSplitReviewCallbackGateway.propose",
                side_effect=propose,
            ),
        ):
            asyncio.run(buttons_by_label(view)["Auto-Split"].callback(interaction))

        self.assertIsNotNone(sessions.get(session_id).auto_split_review)
        self.assertIs(interaction.message.edits[-1]["view"], newer_view)
        self.assertEqual(len(interaction.message.edits), 1)

    def test_failed_auto_split_cannot_repaint_over_newer_review(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(exposure_decision=ENABLED_AUTO_SPLIT),
            context=selective_context(),
        )
        result = _auto_split_result(preview)
        interaction = FakeDiscordInteraction()
        newer_view = object()

        def propose(*args, **kwargs):
            del args, kwargs
            assert result.selection is not None
            auto_split_source = sessions.get(session_id)
            sessions.apply_auto_split_if_current(
                session_id,
                auto_split_source.selection_revision,
                auto_split_source.auto_split_review_revision,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
            interaction.message.edits.append({"view": newer_view})
            raise RuntimeError("older proposal failed")

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "auto_split_start.AutoSplitReviewCallbackGateway.propose",
                side_effect=propose,
            ),
        ):
            asyncio.run(buttons_by_label(view)["Auto-Split"].callback(interaction))

        self.assertIsNotNone(sessions.get(session_id).auto_split_review)
        self.assertIs(interaction.message.edits[-1]["view"], newer_view)
        self.assertEqual(len(interaction.message.edits), 1)
        self.assertIn(
            "temporarily unavailable",
            interaction.followup.sent[-1]["content"],
        )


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


def _auto_split_result(preview) -> AutoSplitReviewResult:
    candidate = _candidate()
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=(OPTION_ID,),
        example_groups=((OPTION_ID, (candidate,)),),
        chosen_examples=((OPTION_ID, candidate),),
        pronunciation_selections=(
            (OPTION_ID, preview.option_by_id(OPTION_ID).pronunciation),
        ),
    )
    return AutoSplitReviewResult(
        AutoSplitProposalStatus.READY,
        selection,
        (
            AutoSplitSenseDispositionEntry(
                OPTION_ID,
                AutoSplitSenseDisposition.ACTIVE,
            ),
        ),
        AutoSplitReviewProvenance(
            "policy",
            "model",
            "digest",
            "analyzer",
            "artifact",
            "corpus",
            1,
            0,
        ),
    )
