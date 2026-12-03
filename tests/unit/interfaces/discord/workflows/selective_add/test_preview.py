"""Focused tests for the selective-add Discord preview view."""

from __future__ import annotations

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch, sentinel

from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.anki_runtime.errors import AnkiAdmissionTimeoutError
from anki_builder_app.deck_content.mutation_results import (
    RemoteMutationStateConflictError,
)
from anki_builder_app.deck_content.sense_split import (
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    SelectiveBundleDefinitionOverride,
    SelectiveCardState,
    SelectiveCardStateSnapshot,
    SelectiveSenseOption,
    SplitEligibilityCode,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.definition import (
    MAX_CUSTOM_DEFINITION_LENGTH,
    SelectiveDefinitionFamilyMenu,
    SelectiveDefinitionFamilyView,
    SelectivePreviewDefinitionModal,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
    SelectivePreviewMode,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    selective_preview_payload_with_pronunciations,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound,
)
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePresenter,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation import (
    BundlePronunciationMenu,
)
from tests.helpers.selective_add_views import (
    BASE_NOTE_KEY,
    SECOND_READING,
    SPLIT_NOTE_KEY,
    SelectiveViewContainer,
    confirmed_unsplit_view,
    buttons_by_label,
    card_entry,
    immediate_to_thread,
    selective_context,
    selective_preview,
    store_selection,
)
from tests.helpers.discord_callbacks import FakeDiscordInteraction


class AdvancedAutoSplitPreviewTests(unittest.TestCase):
    def test_primary_action_respects_language_difficulty_senses_and_existing_cards(self):
        from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus
        preview = _advanced_preview()
        for candidate, expected in (
            (preview, True),
            (replace(preview, example_difficulty="beginner"), False),
            (replace(preview, language_pack_id="japanese"), False),
            (replace(preview, options=preview.options[:1]), False),
            (replace(preview, card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(card_entry(BASE_NOTE_KEY, SelectiveCardState.EXISTING_UNSUSPENDED),),
            )), False),
        ):
            with self.subTest(language=candidate.language_pack_id, difficulty=candidate.example_difficulty, senses=len(candidate.options), existing=candidate.has_existing_cards):
                view = _advanced_view(candidate)
                buttons = buttons_by_label(view)
                self.assertEqual("Auto-Split" in buttons, expected)
                self.assertTrue(any(isinstance(c, BundlePronunciationMenu) for c in view.children))
                self.assertEqual("Auto-Split suggests" in view.current_payload().embeds[0].description, expected)
                if expected:
                    self.assertIn("Keep as one card", buttons)
                    self.assertEqual(view.children[0].label, "Auto-Split")
                    self.assertEqual(sum(isinstance(c, __import__("discord").ui.Button) for c in view.children), 5)
        unavailable = _advanced_view(replace(preview, card_state_snapshot=SelectiveCardStateSnapshot(status=SelectiveCardStatus.UNAVAILABLE)))
        self.assertIn("Retry Card Status", buttons_by_label(unavailable))
        self.assertLessEqual(sum(isinstance(c, __import__("discord").ui.Button) for c in unavailable.children), 5)

    def test_direct_unsplit_route_and_pronunciation_remain_available_with_auto_split(self):
        view = _advanced_view(_advanced_preview())
        self.assertIn("Keep as one card", buttons_by_label(view))
        self.assertIn("Split by meaning", buttons_by_label(view))
        menu = next(c for c in view.children if isinstance(c, BundlePronunciationMenu))
        menu._values = [SECOND_READING]
        changed = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation.prepare_card_state_targets_for_request", return_value=view.preview):
            asyncio.run(menu.callback(changed))
        redrawn = changed.message.edits[-1]["view"]
        self.assertIn("Keep as one card", buttons_by_label(redrawn))
        self.assertEqual(view.sessions.get(view.session_id).selection.bundle_pronunciation_map, {0: SECOND_READING})

    def test_background_status_refresh_retains_unsplit_mode_and_updates_primary_eligibility(self):
        from anki_builder_app.interfaces.discord.workflows.selective_add.preview import SelectivePreviewMode
        from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveCardStatus
        for mode in SelectivePreviewMode:
            with self.subTest(mode=mode):
                view = _advanced_view(_advanced_preview(), mode=mode)
                edits = []
                async def edit(edits=edits, **kwargs):
                    edits.append(kwargs)
                view.card_status.edit = edit
                _, revision = view.sessions.begin_card_state_read(view.session_id, expected_selection_revision=view.source_selection_revision)
                fresh = replace(view.preview, card_state_snapshot=SelectiveCardStateSnapshot(status=SelectiveCardStatus.READY))
                asyncio.run(view.card_status.publish(fresh, revision))
                redrawn = edits[-1]["view"]
                self.assertIs(redrawn.mode, mode)
                self.assertEqual("Auto-Split" in buttons_by_label(redrawn), mode is SelectivePreviewMode.STANDARD)
                self.assertEqual("Auto-Split suggests" in edits[-1]["embeds"][0].description, mode is SelectivePreviewMode.STANDARD)
                redrawn.stop()

    def test_custom_definition_redraw_retains_explicit_unsplit_mode(self):
        from anki_builder_app.interfaces.discord.workflows.selective_add.preview import SelectivePreviewMode
        view = _advanced_view(_advanced_preview(), mode=SelectivePreviewMode.OPTIONS)
        interaction = FakeDiscordInteraction()
        asyncio.run(buttons_by_label(view)["Custom Definition"].callback(interaction))
        modal = interaction.response.modals[-1]
        modal.definition_input._value = "replacement meaning"
        changed = FakeDiscordInteraction()
        with patch("anki_builder_app.interfaces.discord.workflows.selective_add.definition.apply_custom_definition_for_request", return_value=view.preview):
            asyncio.run(modal.on_submit(changed))
        redrawn = changed.message.edits[-1]["view"]
        self.assertIs(redrawn.mode, SelectivePreviewMode.OPTIONS)
        self.assertIn("Back to card choices", buttons_by_label(redrawn))



def _advanced_preview():
    preview = selective_preview()
    second = replace(preview.options[0], option_id="second", sense_index=2, definition="another meaning", note_key="second")
    return replace(preview, language_pack_id="chinese", example_difficulty="advanced", options=(*preview.options, second))


def _advanced_view(preview, **kwargs):
    from pathlib import Path
    from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig, AutoSplitExposureMode
    from anki_builder_app.content.auto_split.policy_release import INITIAL_AUTO_SPLIT_POLICY_RELEASE
    from anki_builder_app.deck_content.workflows.auto_split_review import AutoSplitExposurePolicy
    container = SelectiveViewContainer()
    container.exposure = AutoSplitExposurePolicy(
        SenseAutoSplitConfig(True, frozenset(), "http://ollama", Path("/hanlp"), exposure_mode=AutoSplitExposureMode.ALL_AUTHORIZED),
        replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
    )
    sessions, session_id = store_selection(preview)
    return SelectiveAddPreviewView(session_id, sessions=sessions, container=container, context=selective_context(), **kwargs)


class SelectiveAddPreviewViewTests(unittest.TestCase):
    """Keep write actions aligned with the exact captured card state."""

    def test_unsplit_button_matrix_covers_all_five_card_states(self) -> None:
        cases = (
            (SelectiveCardState.NEW, "Keep as one card", False, False),
            (
                SelectiveCardState.EXISTING_UNSUSPENDED,
                "Keep as one card",
                False,
                True,
            ),
            (
                SelectiveCardState.EXISTING_SUSPENDED,
                "Keep as one card",
                False,
                True,
            ),
            (
                SelectiveCardState.EXISTING_MIXED,
                "Keep as one card",
                False,
                True,
            ),
            (
                SelectiveCardState.EXISTING_NO_CARDS,
                "Keep as one card",
                False,
                True,
            ),
        )

        for state, expected_label, write_disabled, senses_disabled in cases:
            with self.subTest(state=state):
                snapshot = SelectiveCardStateSnapshot(
                    unsplit_cards=(card_entry(BASE_NOTE_KEY, state),)
                )
                view = _view(selective_preview(snapshot=snapshot))
                buttons = buttons_by_label(view)

                self.assertIn(expected_label, buttons)
                self.assertIs(buttons[expected_label].disabled, write_disabled)
                self.assertIs(
                    buttons["Split by meaning"].disabled,
                    senses_disabled,
                )

    def test_partial_existing_unsplit_targets_use_save_copy(self) -> None:
        snapshot = SelectiveCardStateSnapshot(
            unsplit_cards=(
                card_entry(
                    BASE_NOTE_KEY,
                    SelectiveCardState.EXISTING_SUSPENDED,
                ),
                card_entry(
                    f"{BASE_NOTE_KEY}:noun",
                    SelectiveCardState.NEW,
                ),
            )
        )

        view = _view(selective_preview(snapshot=snapshot))
        buttons = buttons_by_label(view)

        self.assertFalse(buttons["Keep as one card"].disabled)
        self.assertTrue(buttons["Split by meaning"].disabled)

    def test_mixed_cardless_targets_save_but_pure_cardless_targets_recreate(
        self,
    ) -> None:
        mixed = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW),
                    card_entry(
                        f"{BASE_NOTE_KEY}:cardless",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            )
        )
        pure = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        BASE_NOTE_KEY,
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                    card_entry(
                        f"{BASE_NOTE_KEY}:cardless",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            )
        )

        self.assertIn("Keep as one card", buttons_by_label(_view(mixed)))
        self.assertIn("Keep as one card", buttons_by_label(_view(pure)))

    def test_existing_split_family_blocks_unsplit_but_keeps_manual_senses(self) -> None:
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                card_entry(
                    SPLIT_NOTE_KEY,
                    SelectiveCardState.EXISTING_SUSPENDED,
                    option_id="b0:s1",
                ),
            )
        )

        view = _view(
            selective_preview(
                option_state=SelectiveCardState.EXISTING_SUSPENDED,
                snapshot=snapshot,
            )
        )
        buttons = buttons_by_label(view)

        self.assertTrue(buttons["Use Split by meaning"].disabled)
        self.assertFalse(buttons["Split by meaning"].disabled)

    def test_disjoint_unsplit_family_keeps_manual_split_route(self) -> None:
        preview = selective_preview()
        verb_base = build_base_note_key(
            trad="term",
            simp="",
            pos_key="verb",
            pinyin="reading-one",
        )
        verb_option = replace(
            preview.options[0],
            base_note_key=verb_base,
            note_key=build_sense_note_key(verb_base, 1),
            card_state=SelectiveCardState.EXISTING_SUSPENDED,
        )
        noun_base = build_base_note_key(
            trad="term",
            simp="",
            pos_key="noun",
            pinyin="reading-one",
        )
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                card_entry(
                    verb_option.note_key,
                    SelectiveCardState.EXISTING_SUSPENDED,
                    option_id=verb_option.option_id,
                ),
            ),
            unsplit_cards=(
                card_entry(
                    noun_base,
                    SelectiveCardState.EXISTING_UNSUSPENDED,
                ),
            ),
        )
        preview = replace(
            preview,
            options=(verb_option,),
            card_state_snapshot=snapshot,
        )

        buttons = buttons_by_label(_view(preview))

        self.assertTrue(buttons["Use Split by meaning"].disabled)
        self.assertFalse(buttons["Split by meaning"].disabled)

    def test_alternate_patch_updates_target_and_suppresses_unsupported_controls(
        self,
    ) -> None:
        snapshot = SelectiveCardStateSnapshot(
            split_cards=(
                card_entry(
                    SPLIT_NOTE_KEY,
                    SelectiveCardState.EXISTING_UNSUSPENDED,
                    option_id="b0:s1",
                ),
            )
        )
        preview = selective_preview(
            option_state=SelectiveCardState.EXISTING_UNSUSPENDED,
            snapshot=snapshot,
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )

        view = _view(preview)
        buttons = buttons_by_label(view)

        self.assertFalse(buttons["Save alternate form"].disabled)
        self.assertTrue(view.custom_definition.disabled)
        self.assertFalse(
            any(
                isinstance(child, BundlePronunciationMenu)
                for child in view.children
            )
        )

    def test_missing_definition_suppresses_unconsumed_reading_controls(
        self,
    ) -> None:
        preview = selective_preview()
        empty_bundle = replace(
            preview.bundles[0],
            definitions=(),
            senses=(),
        )
        preview = replace(
            preview,
            bundles=(empty_bundle,),
            options=(),
        )

        view = _view(preview)

        self.assertTrue(preview.needs_definition_lookup)
        self.assertFalse(
            any(
                isinstance(child, BundlePronunciationMenu)
                for child in view.children
            )
        )

    def test_pronunciation_refresh_uses_the_profile_pinned_by_the_preview(
        self,
    ) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=replace(selective_context(), profile_id=None),
        )
        menu = next(
            child
            for child in view.children
            if isinstance(child, BundlePronunciationMenu)
        )
        menu._values = [SECOND_READING]
        interaction = FakeDiscordInteraction()

        def refresh(_container, context, source_preview, **_kwargs):
            self.assertEqual(context.profile_id, preview.profile_id)
            return source_preview

        with (
            patch(
                "tests.helpers.selective_add_views.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "pronunciation.prepare_card_state_targets_for_request",
                side_effect=refresh,
            ),
        ):
            asyncio.run(menu.callback(interaction))

        self.assertEqual(interaction.followup.sent, [])
        self.assertEqual(len(interaction.message.edits), 1)

    def test_custom_definition_selects_one_exact_multi_pos_family(self) -> None:
        preview = _multi_family_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            mode=SelectivePreviewMode.OPTIONS,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        asyncio.run(
            buttons_by_label(view)["Custom Definition"].callback(interaction)
        )

        family_view = interaction.response.edits[-1]["view"]
        self.assertIsInstance(family_view, SelectiveDefinitionFamilyView)
        menu = next(
            child
            for child in family_view.children
            if isinstance(child, SelectiveDefinitionFamilyMenu)
        )
        self.assertEqual(
            tuple(option.value for option in menu.options),
            ("0", "1"),
        )
        self.assertEqual(
            tuple(option.label for option in menu.options),
            (
                "Card 1 · Noun · 2 senses · reading-one",
                "Card 2 · Verb · 1 sense · reading-one",
            ),
        )
        self.assertEqual(
            tuple(option.description for option in menu.options),
            (
                "New · Dictionary definition · portrayal; portraiture",
                "New · Dictionary definition · to portray a person",
            ),
        )

        menu._values = ["0"]
        modal_interaction = FakeDiscordInteraction()
        asyncio.run(menu.callback(modal_interaction))

        modal = modal_interaction.response.modals[-1]
        self.assertIsInstance(modal, SelectivePreviewDefinitionModal)
        self.assertEqual(modal.bundle_index, 0)
        self.assertEqual(modal.locked_part_of_speech, "Noun")
        self.assertIsNone(modal.pos_input)
        self.assertEqual(
            modal.definition_input.default,
            "1. portrayal; portraiture\n2. realistic representation",
        )
        self.assertNotIn("to portray", modal.definition_input.default)


    def test_custom_definition_routes_only_existing_suspended_family_to_edit(
        self,
    ) -> None:
        preview = _multi_family_preview()
        noun_base = preview.options[0].base_note_key
        preview = replace(
            preview,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        noun_base,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            mode=SelectivePreviewMode.OPTIONS,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()
        asyncio.run(
            buttons_by_label(view)["Custom Definition"].callback(interaction)
        )
        family_view = interaction.response.edits[-1]["view"]
        menu = next(
            child
            for child in family_view.children
            if isinstance(child, SelectiveDefinitionFamilyMenu)
        )
        self.assertEqual(
            menu.options[0].description,
            (
                "Existing · Suspended · use /edit · "
                "portrayal; portraiture"
            ),
        )
        self.assertEqual(
            menu.options[1].description,
            "New · Dictionary definition · to portray a person",
        )

        menu._values = ["0"]
        existing_interaction = FakeDiscordInteraction()
        asyncio.run(menu.callback(existing_interaction))
        self.assertIn(
            "Use `/edit`",
            existing_interaction.response.sent_messages[-1]["content"],
        )

        menu._values = ["1"]
        new_interaction = FakeDiscordInteraction()
        asyncio.run(menu.callback(new_interaction))
        modal = new_interaction.response.modals[-1]
        self.assertEqual(modal.bundle_index, 1)
        self.assertEqual(modal.locked_part_of_speech, "Verb")
        self.assertEqual(modal.definition_input.default, "to portray a person")


    def test_custom_definition_existing_check_uses_selected_bundle_reading(
        self,
    ) -> None:
        preview = selective_preview()
        first_base = build_base_note_key(
            trad="term",
            simp="",
            pos_key="verb",
            pinyin="reading-one",
        )
        option = replace(
            preview.options[0],
            base_note_key=first_base,
            note_key=build_sense_note_key(first_base, 1),
        )
        preview = replace(
            preview,
            options=(option,),
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        first_base,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )
        default_view = _view(preview, mode=SelectivePreviewMode.OPTIONS)
        default_button = default_view.custom_definition
        self.assertFalse(default_button.disabled)
        existing_interaction = FakeDiscordInteraction()
        asyncio.run(default_button.callback(existing_interaction))
        self.assertIn(
            "Use `/edit`",
            existing_interaction.response.sent_messages[-1]["content"],
        )

        sessions, session_id = store_selection(preview)
        sessions.update(
            session_id,
            lambda selection: selection.with_bundle_pronunciation(
                0,
                SECOND_READING,
            ),
        )
        selected_view = SelectiveAddPreviewView(
            session_id,
            mode=SelectivePreviewMode.OPTIONS,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        button = buttons_by_label(selected_view)["Custom Definition"]
        self.assertFalse(button.disabled)

        interaction = FakeDiscordInteraction()
        asyncio.run(button.callback(interaction))
        modal = interaction.response.modals[-1]
        self.assertEqual(modal.bundle_index, 0)
        self.assertEqual(modal.locked_part_of_speech, "Verb")


    def test_custom_definition_modal_preserves_limit_and_explains_overflow(
        self,
    ) -> None:
        preview = _multi_family_preview()
        sessions, session_id = store_selection(preview)
        common = {
            "sessions": sessions,
            "container": SelectiveViewContainer(),
            "context": selective_context(),
            "preview_view_factory": lambda: object(),
            "default_part_of_speech": "Noun",
            "bundle_index": 0,
        }
        at_limit = "x" * MAX_CUSTOM_DEFINITION_LENGTH

        modal = SelectivePreviewDefinitionModal(
            session_id,
            default_definition=at_limit,
            **common,
        )

        self.assertEqual(modal.definition_input.max_length, 4_000)
        self.assertEqual(modal.definition_input.default, at_limit)
        self.assertFalse(modal.generated_draft_too_long)

        overflow = SelectivePreviewDefinitionModal(
            session_id,
            default_definition=at_limit + "x",
            **common,
        )

        self.assertEqual(overflow.definition_input.max_length, 4_000)
        self.assertIsNone(overflow.definition_input.default)
        self.assertTrue(overflow.generated_draft_too_long)
        self.assertIn("Replace Long", overflow.title)
        self.assertIn(
            "too long",
            overflow.definition_input.to_component_dict()["label"],
        )
        self.assertIn("4,001 characters", overflow.definition_input.placeholder)


    def test_custom_definition_disambiguates_matching_family_signatures(
        self,
    ) -> None:
        preview = _matching_family_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            mode=SelectivePreviewMode.OPTIONS,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        asyncio.run(
            buttons_by_label(view)["Custom Definition"].callback(interaction)
        )

        family_view = interaction.response.edits[-1]["view"]
        menu = next(
            child
            for child in family_view.children
            if isinstance(child, SelectiveDefinitionFamilyMenu)
        )
        self.assertEqual(
            tuple(option.label for option in menu.options),
            (
                "Card 1 · Noun · 2 senses · reading-one",
                "Card 2 · Noun · 2 senses · reading-one",
            ),
        )
        self.assertIn("portrayal; portraiture", menu.options[0].description)
        self.assertIn("financial institution", menu.options[1].description)


    def test_custom_family_copy_names_the_visible_unsplit_action(self) -> None:
        preview = _multi_family_preview()
        preview = replace(
            preview,
            bundle_definition_overrides=tuple(
                SelectiveBundleDefinitionOverride(
                    bundle_index,
                    DefinitionOverride(
                        "custom sense",
                        part_of_speech=bundle.part_of_speech_label,
                    ),
                )
                for bundle_index, bundle in enumerate(preview.bundles)
            ),
        )

        payload = selective_preview_payload_with_pronunciations(preview, {})
        view = _view(preview)

        self.assertIn("Keep as one card", buttons_by_label(view))
        self.assertIn(
            "Keep meanings together retains each entry on its own card",
            payload.embeds[0].description,
        )
        self.assertNotIn(
            "Save Cards keeps one unsplit card per family",
            payload.embeds[0].description,
        )

    def test_alternate_patch_orphan_sibling_blocks_direct_write(self) -> None:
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
        preview = selective_preview(
            snapshot=snapshot,
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )

        view = _view(preview)
        buttons = buttons_by_label(view)

        self.assertTrue(buttons["Use /edit"].disabled)
        self.assertTrue(view.custom_definition.disabled)

    def test_definition_lookup_does_not_replace_newer_preview(self) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = SelectiveAddPreviewView(
            session_id,
            mode=SelectivePreviewMode.OPTIONS,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        stale_result = replace(preview, usage_notes="stale lookup result")
        newer_preview = replace(preview, usage_notes="newer preview")
        newer_selection = None

        def lookup(*args, **kwargs):
            nonlocal newer_selection
            del args, kwargs
            newer_selection = sessions.update(
                session_id,
                lambda selection: selection.with_preview(newer_preview),
            )
            return stale_result

        interaction = FakeDiscordInteraction()
        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.lookup_definition_for_request",
                side_effect=lookup,
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Lookup Definition"].callback(
                    interaction
                )
            )

        self.assertIs(sessions.get(session_id).selection, newer_selection)
        self.assertIs(
            sessions.get(session_id).selection.preview,
            newer_preview,
        )
        self.assertEqual(interaction.message.edits, [])
        self.assertEqual(
            interaction.followup.sent[-1]["content"],
            (
                "This preview changed while its definition was being looked "
                "up. The stale result was discarded."
            ),
        )


    def test_unsplit_write_claim_blocks_cancel_and_second_click(self) -> None:
        async def scenario() -> None:
            preview = selective_preview()
            sessions, session_id = store_selection(preview)
            container = SelectiveViewContainer()
            original_get = container.get
            container.get = lambda dependency: (
                object()
                if dependency is DiscordMessagePresenter
                else original_get(dependency)
            )
            view = confirmed_unsplit_view(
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
            with (
                patch(
                    "anki_builder_app.interfaces.discord.workflows."
                    "selective_add.preview.asyncio.to_thread",
                    blocked_to_thread,
                ),
                patch(
                    "anki_builder_app.interfaces.discord.workflows."
                    "selective_add.preview."
                    "send_add_cards_summary_with_actions",
                    new_callable=AsyncMock,
                ) as send_summary,
            ):
                write = asyncio.create_task(
                    buttons_by_label(view)["Save card"].callback(first)
                )
                await started.wait()

                self.assertTrue(sessions.get(session_id).saving)
                await buttons_by_label(view)["Cancel"].callback(canceled)
                await buttons_by_label(view)["Save card"].callback(second)

                self.assertIn(
                    "already in progress",
                    canceled.response.sent_messages[-1]["content"],
                )
                self.assertIn(
                    "already in progress",
                    second.response.sent_messages[-1]["content"],
                )
                release.set()
                await write

            send_summary.assert_awaited_once()
            with self.assertRaises(EditSessionNotFound):
                sessions.get(session_id)
            self.assertEqual(len(first.response.edits[-1]["view"].children), 0)
            self.assertIsNone(first.message.edits[-1]["view"])

        asyncio.run(scenario())

    def test_unsplit_precommit_failure_releases_claim_and_restores_controls(
        self,
    ) -> None:
        preview = selective_preview()
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        async def failed_to_thread(function, /, *args, **kwargs):
            del function, args, kwargs
            raise RuntimeError("precommit failure")

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add."
            "preview.asyncio.to_thread",
            failed_to_thread,
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        self.assertFalse(sessions.get(session_id).saving)
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            SelectiveAddPreviewView,
    SelectivePreviewMode,
        )
        self.assertEqual(
            interaction.followup.sent[-1]["content"],
            "Add failed: The card operation could not finish. "
            "Review the current result before retrying.",
        )

    def test_canceled_callback_retains_claim_until_one_write_is_finalized(self) -> None:
        async def scenario() -> None:
            sessions, session_id = store_selection(selective_preview())
            container = SelectiveViewContainer()
            original_get = container.get
            container.get = lambda dependency: (
                object() if dependency is DiscordMessagePresenter else original_get(dependency)
            )
            view = confirmed_unsplit_view(
                session_id,
                sessions=sessions,
                container=container,
                context=selective_context(),
            )
            started = asyncio.Event()
            release = asyncio.Event()

            async def blocked_write(function, /, *args, **kwargs):
                context = args[1]
                self.assertTrue(context.admission_wait_enabled)
                self.assertTrue(callable(context.admission_progress))
                started.set()
                await release.wait()
                return object()

            first = FakeDiscordInteraction()
            duplicate = FakeDiscordInteraction()
            with (
                patch(
                    "anki_builder_app.interfaces.discord.workflows.selective_add."
                    "preview.asyncio.to_thread",
                    blocked_write,
                ),
                patch(
                    "anki_builder_app.interfaces.discord.workflows.selective_add."
                    "preview.send_add_cards_summary_with_actions",
                    new_callable=AsyncMock,
                ) as summary,
            ):
                pending = asyncio.create_task(
                    buttons_by_label(view)["Save card"].callback(first)
                )
                await started.wait()
                pending.cancel()
                await buttons_by_label(view)["Save card"].callback(duplicate)
                self.assertTrue(sessions.get(session_id).saving)
                self.assertFalse(pending.done())
                self.assertIn(
                    "already in progress", duplicate.response.sent_messages[-1]["content"]
                )
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                summary.assert_awaited_once()
            with self.assertRaises(EditSessionNotFound):
                sessions.get(session_id)

        asyncio.run(scenario())

    def test_admission_exhaustion_restores_selection_and_logs_no_private_error(self) -> None:
        sessions, session_id = store_selection(selective_preview())
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()
        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                new=AsyncMock(side_effect=AnkiAdmissionTimeoutError("private term secret")),
            ) as write,
            self.assertLogs(
                "anki_builder_app.interfaces.discord.workflows.selective_add.preview",
                "WARNING",
            ) as logs,
        ):
            asyncio.run(buttons_by_label(view)["Save card"].callback(interaction))
        write.assert_awaited_once()
        self.assertFalse(sessions.get(session_id).saving)
        self.assertIsInstance(interaction.message.edits[-1]["view"], SelectiveAddPreviewView)
        self.assertIn("waiting limit", interaction.followup.sent[-1]["content"])
        self.assertIn("Review any earlier operation", interaction.followup.sent[-1]["content"])
        self.assertNotIn("another user", interaction.followup.sent[-1]["content"])
        self.assertNotIn("private term secret", " ".join(logs.output))

    def test_mixed_save_authorizes_card_recreation_without_relabeling(self) -> None:
        preview = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW),
                    card_entry(
                        f"{BASE_NOTE_KEY}:cardless",
                        SelectiveCardState.EXISTING_NO_CARDS,
                    ),
                ),
            )
        )
        sessions, session_id = store_selection(preview)
        container = SelectiveViewContainer()
        original_get = container.get
        container.get = lambda dependency: (
            object()
            if dependency is DiscordMessagePresenter
            else original_get(dependency)
        )
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=container,
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.send_add_cards_summary_with_actions",
                new_callable=AsyncMock,
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        self.assertTrue(upsert.call_args.kwargs["recreate_missing_cards"])
        self.assertIn("Saving 2 card targets", interaction.response.edits[0]["content"])

    def test_unsplit_new_to_existing_drift_refreshes_before_second_write(
        self,
    ) -> None:
        initial_entry = card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW)
        preview = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(initial_entry,),
            )
        )
        refreshed = replace(
            preview,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(
                        BASE_NOTE_KEY,
                        SelectiveCardState.EXISTING_SUSPENDED,
                    ),
                ),
            ),
        )
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                side_effect=SelectiveCardStateDriftError(
                    initial_entry,
                    "an existing note",
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        upsert.assert_called_once()
        refresh.assert_called_once()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("Review the refreshed card state", final["content"])
        self.assertIn("Save card", buttons_by_label(final["view"]))

    def test_unsplit_deleted_remote_note_refreshes_as_add_before_second_write(
        self,
    ) -> None:
        initial_entry = card_entry(
            BASE_NOTE_KEY,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )
        preview = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(initial_entry,),
            )
        )
        refreshed = replace(
            preview,
            card_state_snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(
                    card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW),
                ),
            ),
        )
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                side_effect=SelectiveCardStateDriftError(
                    initial_entry,
                    "no note",
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        upsert.assert_called_once()
        refresh.assert_called_once()
        current = sessions.get(session_id)
        self.assertFalse(current.saving)
        self.assertIs(current.selection.preview, refreshed)
        final = interaction.message.edits[-1]
        self.assertIn("Review the refreshed card state", final["content"])
        self.assertIn("Save card", buttons_by_label(final["view"]))

    def test_remote_conflict_refreshes_authoritative_preview_for_second_save(
        self,
    ) -> None:
        initial_entry = card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW)
        preview = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(initial_entry,),
            )
        )
        refreshed = replace(preview, usage_notes="authoritative")
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.refresh_card_states_for_request",
                return_value=refreshed,
            ) as refresh,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.send_add_cards_summary_with_actions"
            ) as summary,
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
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
        self.assertIn("Save card", buttons_by_label(final["view"]))

    def test_remote_conflict_redraw_failure_expires_session_with_fresh_start(
        self,
    ) -> None:
        initial_entry = card_entry(BASE_NOTE_KEY, SelectiveCardState.NEW)
        preview = selective_preview(
            snapshot=SelectiveCardStateSnapshot(
                unsplit_cards=(initial_entry,),
            )
        )
        refreshed = replace(preview, usage_notes="authoritative")
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()
        interaction.message.edit = AsyncMock(
            side_effect=(
                None,
                RuntimeError("refreshed preview redraw failed"),
                RuntimeError("terminal source edit failed"),
            )
        )

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.refresh_card_states_for_request",
                return_value=refreshed,
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        self.assertEqual(interaction.message.edit.await_count, 3)
        self.assertEqual(len(interaction.followup.sent), 1)
        fallback = interaction.followup.sent[0]["content"]
        self.assertIn("did not survive Anki sync", fallback)
        self.assertIn("required second-save controls", fallback)
        self.assertIn("run `/addcards` again", fallback)
        self.assertIn("Nothing will be retried automatically", fallback)

    def test_alternate_remote_conflict_requires_fresh_addcards_session(self) -> None:
        initial_entry = card_entry(
            SPLIT_NOTE_KEY,
            SelectiveCardState.EXISTING_UNSUSPENDED,
            option_id="b0:s1",
        )
        preview = selective_preview(
            option_state=SelectiveCardState.EXISTING_UNSUSPENDED,
            snapshot=SelectiveCardStateSnapshot(
                split_cards=(initial_entry,),
            ),
            split_eligibility_code=SplitEligibilityCode.ALTERNATE_FORM_PATCH,
        )
        sessions, session_id = store_selection(preview)
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.upsert_unsplit_for_request",
                side_effect=RemoteMutationStateConflictError(
                    sentinel.mutation
                ),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.refresh_card_states_for_request"
            ) as refresh,
        ):
            asyncio.run(
                buttons_by_label(view)["Save alternate form"].callback(interaction)
            )

        refresh.assert_not_called()
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        self.assertIn(
            "did not survive Anki sync",
            interaction.message.edits[-1]["content"],
        )
        self.assertIn(
            "run `/addcards` again",
            interaction.message.edits[-1]["content"],
        )

    def test_unsplit_postcommit_summary_failure_uses_terminal_contract(
        self,
    ) -> None:
        sessions, session_id = store_selection(selective_preview())
        container = SelectiveViewContainer()
        original_get = container.get
        container.get = lambda dependency: (
            object()
            if dependency is DiscordMessagePresenter
            else original_get(dependency)
        )
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=container,
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                return_value=object(),
            ) as upsert,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.send_add_cards_summary_with_actions",
                side_effect=RuntimeError("Discord unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.LOGGER.exception"
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        upsert.assert_called_once()
        with self.assertRaises(EditSessionNotFound):
            sessions.get(session_id)
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )

    def test_unsplit_postcommit_finalization_failure_is_not_silent(self) -> None:
        sessions, session_id = store_selection(selective_preview())
        view = confirmed_unsplit_view(
            session_id,
            sessions=sessions,
            container=SelectiveViewContainer(),
            context=selective_context(),
        )
        interaction = FakeDiscordInteraction()

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.asyncio.to_thread",
                immediate_to_thread,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.save_reviewed_unsplit_for_request",
                return_value=object(),
            ) as upsert,
            patch.object(
                sessions,
                "finish_manual_save",
                side_effect=RuntimeError("session store unavailable"),
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.deliver_terminal_status",
                new_callable=AsyncMock,
            ) as deliver_terminal,
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add."
                "preview.LOGGER.exception"
            ),
        ):
            asyncio.run(
                buttons_by_label(view)["Save card"].callback(interaction)
            )

        upsert.assert_called_once()
        deliver_terminal.assert_awaited_once()
        self.assertIn(
            "could not be finalized. Do not retry the write.",
            deliver_terminal.await_args.args[1],
        )


def _view(preview, **kwargs) -> SelectiveAddPreviewView:
    sessions, session_id = store_selection(preview)
    return SelectiveAddPreviewView(
        session_id,
        sessions=sessions,
        container=SelectiveViewContainer(),
        context=selective_context(),
        **kwargs,
    )


def _multi_family_preview():
    preview = selective_preview()
    noun_base = build_base_note_key(
        trad="term",
        simp="",
        pos_key="noun",
        pinyin="reading-one",
    )
    verb_base = build_base_note_key(
        trad="term",
        simp="",
        pos_key="verb",
        pinyin="reading-one",
    )
    noun_bundle = replace(
        preview.bundles[0],
        part_of_speech_key="noun",
        part_of_speech_label="Noun",
        definitions=(
            "portrayal; portraiture",
            "realistic representation",
        ),
    )
    verb_bundle = replace(
        preview.bundles[0],
        definitions=("to portray a person",),
    )
    noun_one = SelectiveSenseOption(
        option_id="b0:s1",
        bundle_index=0,
        sense_index=1,
        pos_key="noun",
        pos_label="Noun",
        definition="portrayal; portraiture",
        definition_source="dictionary",
        pronunciation="reading-one",
        pronunciation_options=preview.options[0].pronunciation_options,
        base_note_key=noun_base,
        note_key=build_sense_note_key(noun_base, 1),
    )
    noun_two = replace(
        noun_one,
        option_id="b0:s2",
        sense_index=2,
        definition="realistic representation",
        note_key=build_sense_note_key(noun_base, 2),
    )
    verb = replace(
        preview.options[0],
        option_id="b1:s1",
        bundle_index=1,
        definition="to portray a person",
        base_note_key=verb_base,
        note_key=build_sense_note_key(verb_base, 1),
    )
    return replace(
        preview,
        bundles=(noun_bundle, verb_bundle),
        options=(noun_one, noun_two, verb),
    )


def _matching_family_preview():
    preview = _multi_family_preview()
    second_bundle = replace(
        preview.bundles[0],
        definitions=(
            "financial institution",
            "edge of a river",
        ),
    )
    second_one = replace(
        preview.options[0],
        option_id="b1:s1",
        bundle_index=1,
        definition="financial institution",
    )
    second_two = replace(
        preview.options[1],
        option_id="b1:s2",
        bundle_index=1,
        definition="edge of a river",
    )
    return replace(
        preview,
        bundles=(preview.bundles[0], second_bundle),
        options=(preview.options[0], preview.options[1], second_one, second_two),
    )


if __name__ == "__main__":
    unittest.main()


class WholeCardReviewNavigationTests(unittest.IsolatedAsyncioTestCase):
    def review(self, *, count=7, page=0, unavailable=False):
        from anki_builder_app.deck_content.workflows.selective_add_models import custom_selective_example_candidate, SelectiveCardStatus
        from anki_builder_app.deck_content.workflows.unsplit_examples import UnsplitExampleSelection, unsplit_example_targets

        original = selective_preview()
        preview = replace(original, language_pack_id="chinese", example_difficulty="beginner",
            bundles=original.bundles * count,
            unsplit_target_identities=tuple((i, f"target-{i}", "Verb") for i in range(count)),
            card_state_snapshot=SelectiveCardStateSnapshot(status=SelectiveCardStatus.UNAVAILABLE if unavailable else SelectiveCardStatus.READY))
        candidate = custom_selective_example_candidate("first", "我每天學習中文。")
        other = custom_selective_example_candidate("second", "她每天學習中文。")
        draft = UnsplitExampleSelection(unsplit_example_targets(preview), tuple((f"target-{i}", (candidate, other)) for i in range(count))).with_ranked_defaults()
        sessions, sid = store_selection(preview)
        sessions.update_unsplit(sid, expected_revision=sessions.get(sid).selection_revision, transition=lambda _: draft)
        container = SelectiveViewContainer()
        return SelectiveAddPreviewView(sid, sessions=sessions, container=container,
            context=selective_context(), mode=SelectivePreviewMode.UNSPLIT, review_page=page)

    async def test_later_card_round_trip_and_control_budget(self):
        import discord
        from anki_builder_app.interfaces.discord.workflows.bilingual_examples import BilingualExampleMenu
        from tests.helpers.selective_add_views import select_by_type

        view = self.review(unavailable=True)
        try:
            click = FakeDiscordInteraction()
            await buttons_by_label(view)["Next cards"].callback(click)
            page = click.response.edits[-1]["view"]
            menu = next(child for child in page.children if isinstance(child, discord.ui.Select))
            self.assertEqual([item.label for item in menu.options], ["Card 6 · Verb", "Card 7 · Verb"])
            self.assertEqual(page.review_card_index, 5)
            menu._values = ["6"]
            selected = FakeDiscordInteraction()
            await menu.callback(selected)
            current = selected.response.edits[-1]["view"]
            self.assertIn("Selected: Card 7", current.current_payload().embeds[0].footer)
            for row in range(5):
                self.assertLessEqual(sum(item.width for item in current.children if item.row == row), 5)
            self.assertIn("Retry Card Status", buttons_by_label(current))
            change = FakeDiscordInteraction()
            await buttons_by_label(current)["Change example"].callback(change)
            chooser = change.response.edits[-1]["view"]
            self.assertEqual(chooser.draft.index, 6)
            alternative = chooser.draft.examples[1]
            menu = select_by_type(chooser, BilingualExampleMenu)
            menu._values = [alternative.option_id]
            await menu.callback(FakeDiscordInteraction())
            self.assertTrue(chooser.review.disabled)
            use = FakeDiscordInteraction()
            await buttons_by_label(chooser)["Use this example"].callback(use)
            confirmed = use.response.edits[-1]["view"]
            back = FakeDiscordInteraction()
            await confirmed.review.callback(back)
            result = back.response.edits[-1]["view"]
            self.assertEqual((result.review_page, result.review_card_index), (1, 6))
            self.assertEqual(dict(result.sessions.get(result.session_id).unsplit_examples.chosen)["target-6"], alternative)
            previous = FakeDiscordInteraction()
            await buttons_by_label(result)["Previous cards"].callback(previous)
            self.assertEqual(previous.response.edits[-1]["view"].review_card_index, 0)
        finally:
            await view.container.preview_tasks.aclose()
            await view.container.translations.aclose()

    async def test_full_text_is_private_and_does_not_interrupt_pending_translation(self):
        from tests.helpers.example_translations import HeldExecutor, Translator, service
        from tests.helpers.discord_callbacks import FakeDiscordMessage

        view = self.review(count=1)
        container = view.container
        held, translator = HeldExecutor(), Translator()
        container.translations = service(translator, held, wait_seconds=0)
        message = FakeDiscordMessage()
        view.after_delivery(message.edit, view.current_payload())
        try:
            await held.started.wait()
            controls = tuple(child.custom_id for child in view.children)
            full = FakeDiscordInteraction()
            full.data = {"custom_id": view.full_text_button.custom_id}
            # Discord checks the view before invoking its button callback.
            self.assertTrue(await view.interaction_check(full))
            await view.full_text_button.callback(full)
            self.assertTrue(full.response.sent_messages[-1]["ephemeral"])
            self.assertIn("Translating English", full.response.sent_messages[-1]["embeds"][0].description)
            self.assertFalse(view.is_finished())
            self.assertEqual(len(held.users), 1)
            held.release.set()
            await view.review_english_task
            self.assertEqual(len(translator.calls), 1)
            self.assertEqual(tuple(child.custom_id for child in view.children), controls)
            self.assertIn("English 我每天", message.edits[-1]["embeds"][0].fields[0].value)
            intruder = FakeDiscordInteraction(user_id=999)
            await view.full_text_button.callback(intruder)
            self.assertTrue(intruder.response.sent_messages[-1]["ephemeral"])
            self.assertNotIn("embeds", intruder.response.sent_messages[-1])
            await view.back_to_choices(FakeDiscordInteraction())
            stale = FakeDiscordInteraction()
            await view.full_text_button.callback(stale)
            self.assertTrue(stale.response.sent_messages[-1]["ephemeral"])
            self.assertNotIn("embeds", stale.response.sent_messages[-1])
        finally:
            held.release.set()
            await container.preview_tasks.aclose()
            await container.translations.aclose()

    async def test_full_text_overflow_sends_complete_private_attachment_without_provider_work(self):
        from anki_builder_app.interfaces.discord.workflows.example_translations import ExampleTranslations

        view = self.review(count=1)
        sessions, sid = view.sessions, view.session_id
        draft = sessions.get(sid).unsplit_examples
        original = dict(draft.chosen)["target-0"]
        sentence = "我每天學習中文。" * 700
        changed = replace(draft, chosen=(("target-0", replace(original, text=sentence)),))
        sessions.update_unsplit(sid, expected_revision=sessions.get(sid).selection_revision, transition=lambda _: changed)
        current = view.status_view_factory()
        translation = AsyncMock()
        get = view.container.get
        view.container.get = lambda dependency: translation if dependency is ExampleTranslations else get(dependency)
        captured = {}

        async def send(content="", **kwargs):
            captured.update(kwargs)
            captured["text"] = kwargs["files"][0].fp.read().decode("utf-8")

        click = FakeDiscordInteraction()
        click.response.send_message = send
        try:
            await current.full_text_button.callback(click)
            self.assertTrue(captured["ephemeral"])
            self.assertIn(sentence, captured["text"])
            self.assertTrue(captured["files"][0].fp.closed)
            translation.prepare.assert_not_called()
            self.assertEqual(sessions.get(sid).unsplit_examples, changed)
        finally:
            await view.container.preview_tasks.aclose()
            await view.container.translations.aclose()

    async def test_exhausted_translation_cache_settles_without_permanent_loading(self):
        from tests.helpers.example_translations import Translator, service
        from tests.helpers.discord_callbacks import FakeDiscordMessage

        view = self.review(count=1)
        translator = Translator()
        view.container.translations = service(translator)
        cache = view.sessions.get(view.session_id).example_translations
        cache.english.update({str(i): "cached" for i in range(256)})
        message = FakeDiscordMessage()
        try:
            view.after_delivery(message.edit, view.current_payload())
            await view.review_english_task
            self.assertIn("English translation unavailable", message.edits[-1]["embeds"][0].fields[0].value)
            self.assertNotIn("Translating English", message.edits[-1]["embeds"][0].fields[0].value)
            self.assertEqual(translator.calls, [])
        finally:
            await view.container.preview_tasks.aclose()
            await view.container.translations.aclose()
