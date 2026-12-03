from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import discord

from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposureDecision,
    AutoSplitExposurePolicy,
    AutoSplitExposureState,
    AutoSplitReviewEntryPoint,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    RebuildSelectionState,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveCardStateEntry,
    SelectiveCardStateSnapshot,
    SelectiveExampleCandidate,
    SelectiveSenseOption,
    SelectiveSenseSelection,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.store import EditSessionStore
from anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection import (
    RebuildSenseSelectionMenu,
    RebuildSplitSenseSelectionView,
)


class RebuildAutoSplitSenseSelectionTests(unittest.IsolatedAsyncioTestCase):
    def test_auto_select_button_is_available_for_all_visible_multi_sense_options(
        self,
    ) -> None:
        exposure = _exposure()
        true_split = _preview()
        singleton_only = replace(
            true_split,
            options=(
                replace(
                    true_split.options[0],
                    pos_key="noun",
                    pos_label="noun",
                    base_note_key="noun:base",
                    note_key="noun:base",
                ),
                replace(
                    true_split.options[1],
                    pos_key="verb",
                    pos_label="verb",
                    base_note_key="verb:base",
                    note_key="verb:base",
                ),
            ),
        )

        cross_pos_view = _view(singleton_only, exposure=exposure)
        within_pos_view = _view(true_split, exposure=exposure)

        self.assertTrue(_has_button(cross_pos_view, "Review Auto-Split"))
        self.assertTrue(_has_button(within_pos_view, "Review Auto-Split"))

    def test_ineligible_chinese_preview_keeps_disabled_control_and_reason(
        self,
    ) -> None:
        preview = replace(_preview(), options=(_preview().options[0],))

        view = _view(preview, exposure=_exposure())
        button = _button(view, "Review Auto-Split")

        self.assertTrue(button.disabled)
        self.assertIn(
            "at least 2 visible senses; this preview has 1",
            view.current_content(),
        )

    def test_japanese_preview_hides_auto_select_control(self) -> None:
        preview = replace(_preview(), language_pack_id="japanese")

        view = _view(preview, exposure=_exposure())

        self.assertFalse(_has_button(view, "Review Auto-Split"))

    def test_profile_difficulty_hides_only_beginner_auto_split(self) -> None:
        for difficulty in ("beginner", "advanced"):
            with self.subTest(difficulty=difficulty):
                view = _view(
                    replace(_preview(), example_difficulty=difficulty),
                    exposure=_exposure(),
                )
                self.assertEqual(
                    _has_button(view, "Review Auto-Split"),
                    difficulty == "advanced",
                )
                self.assertTrue(_has_button(view, "Continue"))
                self.assertTrue(any(isinstance(child, RebuildSenseSelectionMenu) for child in view.children))
                self.assertNotIn("Review Auto-Split", view.current_content())

    def test_existing_family_remains_eligible_in_rebuild(self) -> None:
        preview = replace(
            _preview(),
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    SelectiveCardStateEntry(
                        note_key="base",
                        label="Noun",
                        card_state=SelectiveCardState.EXISTING_UNSUSPENDED,
                    ),
                ),
            ),
        )

        view = _view(preview, exposure=_exposure())
        button = _button(view, "Review Auto-Split")

        self.assertFalse(button.disabled)
        self.assertEqual(
            view.current_content(),
            "Select senses to create from this card.\n\n"
            "**Selected Senses**\nNone selected.",
        )

    def test_cross_page_selections_keep_definitions_in_labels_and_summary(
        self,
    ) -> None:
        first = _preview().options[0]
        options = tuple(
            replace(
                first,
                option_id=f"sense-{index}",
                sense_index=index,
                definition=f"meaning {index}",
                note_key=f"base:s{index}",
            )
            for index in range(1, 27)
        )
        preview = replace(_preview(), options=options)
        view = _view(
            preview,
            exposure=_exposure(),
            selected_option_ids=(options[0].option_id, options[-1].option_id),
            page=1,
        )
        menu = next(
            child
            for child in view.children
            if isinstance(child, RebuildSenseSelectionMenu)
        )

        self.assertEqual(len(menu.options), 1)
        self.assertEqual(
            menu.options[0].label,
            "New · noun 26 · meaning 26",
        )
        self.assertEqual(menu.options[0].description, "meaning 26")
        self.assertTrue(menu.options[0].default)
        self.assertIn(
            "noun sense 1: meaning 1\nnoun sense 26: meaning 26",
            view.current_content(),
        )

    async def test_selection_callback_refreshes_selected_definition(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        navigator = _Navigator(_result(preview), exposure=_exposure())
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        menu = next(
            child
            for child in view.children
            if isinstance(child, RebuildSenseSelectionMenu)
        )
        menu._values = [preview.options[1].option_id]
        interaction = _Interaction()

        await menu.callback(interaction)

        edit = interaction.response.edits[-1]
        self.assertIn(
            "**Selected Senses**\nnoun sense 2: meaning 2",
            edit["content"],
        )
        self.assertEqual(
            rebuild.get_selection(session_id).selection.selected_option_ids,
            (preview.options[1].option_id,),
        )

    async def test_auto_select_uses_reviewed_examples_without_lookup(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        result = _result(preview)
        navigator = _Navigator(result)
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        current = sessions.get(session_id)
        self.assertIsNotNone(current.auto_split_review)
        self.assertTrue(rebuild.get_selection(session_id).selection.complete)
        self.assertEqual(navigator.load_calls, 0)
        self.assertIs(
            interaction.message.edits[-1]["view"],
            navigator.disposition_view,
        )

    async def test_auto_select_timeout_restores_manual_view(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        navigator = _Navigator(_result(preview))
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection.AUTO_SPLIT_UI_TIMEOUT_SECONDS",
                0.0,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection.asyncio.to_thread",
                _pending_to_thread,
            ),
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        current = sessions.get(session_id)
        self.assertIsNone(current.auto_split_review)
        self.assertEqual(
            rebuild.get_selection(session_id).selection.selected_option_ids,
            (),
        )
        self.assertIs(interaction.message.edits[-1]["view"], navigator.manual_view)
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Automatic split review is temporarily unavailable.",
        )

    async def test_zero_matches_enters_review_with_every_sense_unresolved(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        selection = SelectiveSenseSelection(preview)
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                selection,
            ),
        )
        result = AutoSplitReviewResult(
            AutoSplitProposalStatus.ABSTAINED,
            selection,
            tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    AutoSplitSenseDisposition.NEEDS_REVIEW,
                    AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                )
                for option in preview.options
            ),
            AutoSplitReviewProvenance(
                "policy",
                "model",
                "digest",
                "analyzer",
                "artifact",
                "corpus",
                0,
                len(preview.options),
                (AutoSplitReasonCode.NO_CORPUS_CANDIDATE.value,),
            ),
        )
        navigator = _Navigator(result)
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split.sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        current = sessions.get(session_id).auto_split_review
        assert current is not None
        self.assertTrue(
            all(
                entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
                for entry in current.dispositions
            )
        )
        review_view = interaction.message.edits[-1]["view"]
        self.assertIs(review_view, navigator.disposition_view)
        with self.assertRaisesRegex(ValueError, "unresolved"):
            rebuild.begin_auto_split_confirmation(session_id, current.revision)
        self.assertEqual(interaction.followup.messages, [])

    async def test_stale_auto_split_cannot_replace_newer_manual_selection(
        self,
    ) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        navigator = _Navigator(_result(preview))
        navigator.before_propose = lambda: rebuild.update_selection(
            session_id,
            lambda selection: selection.with_page_selection(
                (preview.options[0].option_id,),
                (preview.options[0].option_id,),
            ),
        )
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split."
            "sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        current = rebuild.get_selection(session_id).selection
        self.assertEqual(
            current.selected_option_ids,
            (preview.options[0].option_id,),
        )
        self.assertIsNone(sessions.get(session_id).auto_split_review)
        self.assertEqual(interaction.message.edits, [])
        self.assertIn("stale recommendation", interaction.followup.messages[-1]["content"])

    async def test_stale_auto_split_cannot_repaint_over_newer_review(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        result = _result(preview)
        navigator = _Navigator(result)
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()
        newer_view = object()

        def install_newer_review() -> None:
            assert result.selection is not None
            auto_split_revisions = rebuild.get_selection_with_revisions(session_id)[1:]
            rebuild.apply_auto_split_if_current(
                session_id,
                *auto_split_revisions,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
            interaction.message.edits.append({"view": newer_view})

        navigator.before_propose = install_newer_review

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split."
            "sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        self.assertIsNotNone(sessions.get(session_id).auto_split_review)
        self.assertIs(interaction.message.edits[-1]["view"], newer_view)
        self.assertEqual(len(interaction.message.edits), 1)

    async def test_failed_auto_split_cannot_repaint_over_newer_review(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        result = _result(preview)
        navigator = _Navigator(result)
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()
        newer_view = object()

        def install_newer_review() -> None:
            assert result.selection is not None
            auto_split_revisions = rebuild.get_selection_with_revisions(session_id)[1:]
            rebuild.apply_auto_split_if_current(
                session_id,
                *auto_split_revisions,
                result.selection,
                result.provenance,
                result.dispositions,
                result.review_candidates,
            )
            interaction.message.edits.append({"view": newer_view})

        navigator.before_propose = install_newer_review
        navigator.propose_error = RuntimeError("older proposal failed")

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split."
            "sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        self.assertIsNotNone(sessions.get(session_id).auto_split_review)
        self.assertIs(interaction.message.edits[-1]["view"], newer_view)
        self.assertEqual(len(interaction.message.edits), 1)
        self.assertIn(
            "temporarily unavailable",
            interaction.followup.messages[-1]["content"],
        )

    async def test_auto_split_completion_after_cancel_is_terminal(self) -> None:
        store = EditSessionStore(id_factory=lambda: "session")
        sessions = EditSessionService(store)
        rebuild = RebuildSessionService(store)
        session_id = sessions.create(_state(), user_id=42, guild_id=None)
        preview = _preview()
        rebuild.set_selection(
            session_id,
            RebuildSelectionState(
                "term",
                CardScheduleSummary(1, (), False),
                SelectiveSenseSelection(preview),
            ),
        )
        navigator = _Navigator(_result(preview))
        navigator.before_propose = lambda: rebuild.clear_selection(session_id)
        view = RebuildSplitSenseSelectionView(
            session_id,
            sessions=sessions,
            rebuild_sessions=rebuild,
            navigator=navigator,
        )
        interaction = _Interaction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.rebuild_split."
            "sense_selection.asyncio.to_thread",
            _immediate_to_thread,
        ):
            await _button(view, "Review Auto-Split").callback(interaction)

        self.assertEqual(interaction.message.edits, [])
        self.assertIn("stale recommendation", interaction.followup.messages[-1]["content"])


class _Navigator:
    def display(self):
        from tests.helpers.discord_display import ChineseDisplayFormatter
        return ChineseDisplayFormatter("both", "zh")

    def __init__(self, result, *, exposure=None) -> None:
        self.result = result
        self.exposure = exposure
        self.example_view = discord.ui.View()
        self.disposition_view = _PayloadView()
        self.manual_view = discord.ui.View()
        self.load_calls = 0
        self.before_propose = None
        self.propose_error = None

    def auto_split_decision(self, preview) -> AutoSplitExposureDecision:
        if self.exposure is None:
            return AutoSplitExposureDecision(AutoSplitExposureState.ENABLED)
        return self.exposure.decision(
            preview,
            user_id=42,
            entrypoint=AutoSplitReviewEntryPoint.REBUILD_CARD,
        )

    async def propose_auto_split(self, preview, *, progress=None):
        del progress
        del preview
        if self.before_propose is not None:
            self.before_propose()
        if self.propose_error is not None:
            raise self.propose_error
        return self.result

    def sense_selection_view(self):
        return self.manual_view

    def schedule_selection_view(self):
        return discord.ui.View()

    def example_selection_view(self):
        return self.example_view

    def auto_split_disposition_review_view(self, *, index=None):
        self.disposition_view.index = index
        return self.disposition_view

    def auto_split_confirmation_view(self):
        return _PayloadView()

    async def load_examples(self, interaction, *, preserve_option_id):
        del interaction, preserve_option_id
        self.load_calls += 1


class _PayloadView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__()
        self.index = 0

    def current_payload(self) -> DiscordMessagePayload:
        return DiscordMessagePayload(content="Review Auto-Split dispositions.")


class _Interaction:
    def __init__(self) -> None:
        self.user = SimpleNamespace(id=42)
        self.response = _Editor()
        self.message = _Editor()
        self.followup = _Followup()


class _Editor:
    def __init__(self) -> None:
        self.edits = []

    async def edit_message(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def edit(self, **kwargs) -> None:
        self.edits.append(kwargs)

    async def send_message(self, content, **kwargs) -> None:
        self.edits.append({"content": content, **kwargs})


class _Followup:
    def __init__(self) -> None:
        self.messages = []

    async def send(self, *args, **kwargs) -> None:
        content = args[0] if args else kwargs.pop("content", None)
        self.messages.append({"content": content, **kwargs})


def _button(view, label):
    return next(child for child in view.children if child.label == label)


def _has_button(view, label) -> bool:
    return any(getattr(child, "label", None) == label for child in view.children)


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


async def _pending_to_thread(function, /, *args, **kwargs):
    del function, args, kwargs
    await asyncio.Future()


def _state() -> NoteEditState:
    return NoteEditState(1, "key", "revision", {}, "profile", "template")


def _exposure() -> AutoSplitExposurePolicy:
    return AutoSplitExposurePolicy(
        SenseAutoSplitConfig(
            True,
            frozenset({42}),
            "http://ollama",
            Path("/hanlp"),
            exposure_mode=AutoSplitExposureMode.ALLOWLIST,
        ),
        replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
    )


def _view(
    preview: SelectiveAddPreview,
    *,
    exposure: AutoSplitExposurePolicy,
    selected_option_ids: tuple[str, ...] = (),
    page: int = 0,
) -> RebuildSplitSenseSelectionView:
    store = EditSessionStore(id_factory=lambda: "session")
    sessions = EditSessionService(store)
    rebuild = RebuildSessionService(store)
    session_id = sessions.create(_state(), user_id=42, guild_id=None)
    rebuild.set_selection(
        session_id,
        RebuildSelectionState(
            "term",
            CardScheduleSummary(1, (), False),
            SelectiveSenseSelection(
                preview,
                page=page,
                selected_option_ids=selected_option_ids,
            ),
        ),
    )
    return RebuildSplitSenseSelectionView(
        session_id,
        sessions=sessions,
        rebuild_sessions=rebuild,
        navigator=_Navigator(_result(preview), exposure=exposure),
    )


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


def _result(preview: SelectiveAddPreview) -> AutoSplitReviewResult:
    candidates = {
        option.option_id: SelectiveExampleCandidate(
            f"{option.option_id}:auto",
            f"sentence {option.sense_index}",
            "",
            "UNPC",
            "auto-split",
            "corpus",
            "UNPC",
        )
        for option in preview.options
    }
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=tuple(candidates),
        example_groups=tuple(
            (option_id, (candidate,)) for option_id, candidate in candidates.items()
        ),
        chosen_examples=tuple(candidates.items()),
        pronunciation_selections=tuple(
            (option.option_id, option.pronunciation) for option in preview.options
        ),
    )
    return AutoSplitReviewResult(
        AutoSplitProposalStatus.READY,
        selection,
        tuple(
            AutoSplitSenseDispositionEntry(
                option_id,
                AutoSplitSenseDisposition.ACTIVE,
            )
            for option_id in candidates
        ),
        AutoSplitReviewProvenance(
            "policy",
            "model",
            "digest",
            "analyzer",
            "artifact",
            "corpus",
            len(candidates),
            0,
        ),
    )


if __name__ == "__main__":
    unittest.main()
