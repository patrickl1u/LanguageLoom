"""Tests for selective-add preparation and its complete Discord journey."""

from __future__ import annotations

from tests.helpers.discord_display import DisplayRequest, ChineseDisplayFormatter

import asyncio
import unittest
from functools import partial
from tests.helpers.selective_add_views import confirmed_unsplit_view
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
)
from anki_builder_app.content.definition_lookup import (
    DefinitionOverride,
)
from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AUTO_SPLIT_EXAMPLE_SOURCE_FILTER,
    AutoSplitExposurePolicy,
    AutoSplitReviewProvenance,
    AutoSplitReviewResult,
)
from anki_builder_app.content.auto_split.models import (
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
)
from anki_builder_app.content.dictionaries.entries import (
    mandarin_pronunciation_option,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from anki_builder_app.deck_content.templates import (
    ChineseVocabTemplate,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.models import (
    UpsertSummary,
)
from anki_builder_app.deck_content.auto_split_mutation_journal import (
    AutoSplitMutationEntrypoint,
    AutoSplitMutationPhase,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationIdentity,
    MutationRecoveryRequiredError,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
    pending_mutation,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostconditionFormatError,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
    build_sense_note_key,
    equivalent_base_note_keys,
    equivalent_sense_note_keys,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    AutoSplitCompensatedError,
    AutoSplitRecoveryRequiredError,
    SENSE_SPLIT_TAG,
    SENSE_SPLIT_SUSPENDED_TAG,
    SENSE_SPLIT_UNRESOLVED_TAG,
    SENSE_SPLIT_NEEDS_CORPUS_TAG,
    SENSE_SPLIT_REVIEW_NEEDED_TAG,
)
from anki_builder_app.deck_content.workflows.auto_split_dispositions import (
    AutoSplitReviewCandidateOption,
    AutoSplitSenseDisposition,
    AutoSplitSenseDispositionEntry,
    selection_with_auto_split_review_candidate,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    DictionaryMatchConfirmation,
    SelectiveAddPreview,
    SelectiveCardState,
    SelectiveExampleCandidate,
    SelectiveSenseSelection,
    custom_selective_example_candidate,
)
from anki_builder_app.deck_content.workflows.selective_card_state import (
    SelectiveCardStateDriftError,
)
import anki_builder_app.interfaces.discord.workflows.selective_add.confirmation as selective_add_confirmation
import anki_builder_app.interfaces.discord.workflows.selective_add.preparation as selective_add_adapter
from anki_builder_app.interfaces.discord.workflows.selective_add.confirmation import (
    DictionaryMatchConfirmationView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.definition import (
    SelectivePreviewDefinitionModal,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.preview import (
    SelectiveAddPreviewView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.pronunciation import (
    BundlePronunciationMenu,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.requests import (
    lookup_definition_for_request,
    upsert_definition_lookup_for_request,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.sense_selection import (
    SenseSelectionMenu,
    SenseSelectionView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_review import (
    SelectiveAutoSplitDispositionReviewView,
)
from anki_builder_app.interfaces.discord.workflows.selective_add.examples import (
    ExampleSelectionMenu,
    ExampleSelectionView,
    SelectiveCustomExampleModal,
    SelectiveSenseDefinitionModal,
    SensePronunciationMenu,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.options import (
    example_option_description,
    example_option_label,
    sense_option_label,
    sense_option_status,
)
from anki_builder_app.interfaces.discord.workflows.selective_add_presentation.preview import (
    dictionary_match_confirmation_payload,
    selective_example_lookup_loading_payload,
    selective_llm_example_loading_payload,
    selective_preview_payload,
    selective_preview_payload_with_pronunciations,
    selective_sense_selection_payload,
    selective_split_add_loading_payload,
)
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.note_state import NoteEditState
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionNotFound,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    DictionarySenseData,
    DictionarySuggestion,
    LanguageExample,
)
from tests.helpers.edit_sessions import build_edit_session_services
from tests.helpers.language_packs import japanese_language_pack

from tests.helpers.selective_add_views import FakeContainer, WorkflowInteraction as FakeInteraction, _context, _disabled_auto_split_exposure
from tests.helpers.selective_workflows import (
    _ready_preview,
    FakeAddCardExampleProvider,
    FakeAnkiClientFactory,
    FakeAudioFacade,
    FakeAutoSplitMutationJournal,
    FakeContentExampleProvider,
    FakeCorpusProvider,
    FakeDefinitionLookupProvider,
    FakePositioningService,
    FakeSenseFallbackProvider,
    MISSING_TERM,
    MissingDefinitionLanguagePack,
    MultiReadingSenseLanguagePack,
    SECONDARY,
    SelectiveLanguagePack,
    TERM,
    _definition_lookup_result,
    _workflow,
)


EXAMPLE_TEXT = "\u6211\u8a8d\u540c\u9019\u500b\u770b\u6cd5\u3002"
SAME_FORM_TERM = "\u6ccc\u5c3f"
SAME_FORM_PINYIN = "m\u00ecni\u00e0o"
DAFU = "\u5927\u592b"
DAFU_DOCTOR_PINYIN = "d\u00e0ifu"
DAFU_OFFICIAL_PINYIN = "d\u00e0f\u016b"
class SelectiveAddAdapterBoundaryTests(unittest.TestCase):
    def test_neutral_application_types_are_not_reexported(self) -> None:
        moved_names = (
            "CardScheduleSummary",
            "SelectiveAddPreview",
            "SelectiveExampleCandidate",
            "SelectiveSenseExampleWorkflow",
            "SelectiveSensePreviewWorkflow",
            "SelectiveSenseOption",
            "SelectiveUnsplitAddWorkflow",
            "SenseSplitCardWorkflow",
            "SplitCandidateBuild",
            "custom_selective_example_candidate",
            "definition_lookup_example",
        )

        self.assertEqual(
            [name for name in moved_names if hasattr(selective_add_adapter, name)],
            [],
        )


class SelectiveCardWorkflowTests(unittest.TestCase):
    """Verify selective split add-card service behavior."""

    def test_prepare_add_previews_validates_and_deduplicates_complete_batch(
        self,
    ) -> None:
        workflow = _workflow()

        previews = workflow.preview.prepare_add_previews(f"{TERM}\nsecond\n{TERM}", 2)

        self.assertEqual([preview.term for preview in previews], [TERM, "second"])
        with self.assertRaisesRegex(ValueError, "no terms found"):
            workflow.preview.prepare_add_previews(" \n ", 2)
        with self.assertRaisesRegex(ValueError, "max per command is 2"):
            workflow.preview.prepare_add_previews(f"{TERM}\nsecond\nthird", 2)

    def test_sense_aware_preview_maps_readings_and_unsplit_selection(self) -> None:
        audio = FakeAudioFacade()
        workflow = _workflow(
            language_pack=SenseAwareSelectiveLanguagePack(),
            audio_facade=audio,
        )

        preview = _ready_preview(workflow.preview, DAFU)

        by_definition = {option.definition: option for option in preview.options}
        self.assertEqual(
            by_definition["(medical) doctor"].pronunciation,
            DAFU_DOCTOR_PINYIN,
        )
        self.assertEqual(
            by_definition["historical official"].pronunciation,
            DAFU_OFFICIAL_PINYIN,
        )
        self.assertEqual(
            by_definition["a surname"].pronunciation,
            DAFU_OFFICIAL_PINYIN,
        )
        payload = selective_preview_payload(preview)
        self.assertNotIn("Pronunciation conflict", payload.embeds[0].description)
        sense_fields = "\n".join(field.value for field in payload.embeds[0].fields if "sense" in field.name.casefold())
        self.assertIn(DAFU_DOCTOR_PINYIN, sense_fields)
        self.assertIn(DAFU_OFFICIAL_PINYIN, sense_fields)
        menu = _select(
            _preview_view(object(), _context(), preview), BundlePronunciationMenu
        )
        self.assertEqual(
            [option.value for option in menu.options],
            [DAFU_DOCTOR_PINYIN, DAFU_OFFICIAL_PINYIN],
        )

        summary = workflow.unsplit.upsert_unsplit(
            preview,
            bundle_pronunciations={0: DAFU_OFFICIAL_PINYIN},
            user_id=123,
            guild_id=456,
        )

        noun = next(
            candidate
            for candidate in summary.candidates
            if candidate.detail_label == "Noun"
        )
        name = next(
            candidate
            for candidate in summary.candidates
            if candidate.detail_label == "Name"
        )
        self.assertEqual(noun.fields["Pinyin"], DAFU_OFFICIAL_PINYIN)
        self.assertIn(DAFU_OFFICIAL_PINYIN, noun.fields["NoteKey"])
        self.assertEqual(name.fields["Pinyin"], DAFU_OFFICIAL_PINYIN)
        self.assertEqual(audio.word_calls[0][1], DAFU_OFFICIAL_PINYIN)
        with self.assertRaisesRegex(ValueError, "unknown bundles"):
            workflow.unsplit.upsert_unsplit(
                preview,
                bundle_pronunciations={99: DAFU_OFFICIAL_PINYIN},
                user_id=123,
                guild_id=456,
            )

    def test_multi_reading_selection_reaches_llm_candidate_and_redraw(self) -> None:
        fallback = FakeSenseFallbackProvider()
        audio = FakeAudioFacade()
        workflow = _workflow(
            language_pack=MultiReadingSenseLanguagePack(),
            sense_fallback_provider=fallback,
            audio_facade=audio,
        )
        preview = _ready_preview(workflow.preview, TERM)
        option = preview.options[0]
        example = SelectiveExampleCandidate(
            "b0:s1:c0",
            EXAMPLE_TEXT,
            "",
            "General",
            "general",
            "corpus",
            "GEN",
        )
        container = FakeContainer(workflow=workflow)
        view = _example_view(
            container,
            _context(),
            preview,
            (option.option_id,),
            {option.option_id: ()},
            pronunciation_selections={option.option_id: "pi\u00e1ny\u00ed"},
        )
        menu = _select(view, SensePronunciationMenu)
        self.assertIn(
            "Pinyin: `pi\u00e1ny\u00ed`", view.current_payload().embeds[0].description
        )
        self.assertEqual(
            [choice.description for choice in menu.options],
            ["Putonghua", "Guoyu"],
        )
        menu._values = ["pi\u00e1nyi"]
        interaction = FakeInteraction()
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(menu.callback(interaction))
        self.assertEqual(interaction.response.deferred, [])
        self.assertEqual(len(interaction.response.edits), 1)
        redrawn = interaction.message.edits[-1]["view"]
        self.assertEqual(
            redrawn.selection.pronunciation_selection_map[option.option_id],
            "pi\u00e1nyi",
        )

        workflow.examples.generate_llm_examples(
            preview,
            option.option_id,
            pronunciation="pi\u00e1ny\u00ed",
        )
        self.assertEqual(fallback.generation_calls[0].pronunciation, "pi\u00e1ny\u00ed")
        summary = workflow.split.upsert_split_selection(
            preview,
            {option.option_id: example},
            user_id=123,
            guild_id=456,
            sense_pronunciations={option.option_id: "pi\u00e1ny\u00ed"},
        )
        candidate = summary.candidates[0]
        self.assertEqual(candidate.fields["Pinyin"], "pi\u00e1ny\u00ed")
        self.assertIn("pi\u00e1ny\u00ed", candidate.fields["NoteKey"])
        self.assertEqual(audio.word_calls[-1][1], "pi\u00e1ny\u00ed")
        self.assertEqual(audio.sentence_calls[-1][2], "pi\u00e1ny\u00ed")
        with self.assertRaisesRegex(ValueError, "invalid pronunciation"):
            workflow.split.upsert_split_selection(
                preview,
                {option.option_id: example},
                user_id=123,
                guild_id=456,
                sense_pronunciations={option.option_id: "regional"},
            )

        overloaded = replace(preview, bundles=preview.bundles * 5)
        overloaded_view = _preview_view(object(), _context(), overloaded)
        self.assertTrue(overloaded_view.add_unsplit.disabled)
        self.assertFalse(
            any(
                isinstance(child, BundlePronunciationMenu)
                for child in overloaded_view.children
            )
        )

    def test_custom_definition_keeps_reviewed_reading_through_preview_and_write(
        self,
    ) -> None:
        selected_reading = "pi\u00e1ny\u00ed"
        factory = FakeAnkiClientFactory()
        workflow = _workflow(
            language_pack=MultiReadingSenseLanguagePack(),
            client_factory=factory,
        )
        container = FakeContainer(workflow=workflow)
        view = _preview_view(
            container,
            _context(),
            _ready_preview(workflow.preview, TERM),
        )
        reading_menu = _select(view, BundlePronunciationMenu)
        reading_menu._values = [selected_reading]
        reading_interaction = FakeInteraction()
        with patch(
            "tests.helpers.selective_add_views.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(reading_menu.callback(reading_interaction))
        self.assertEqual(reading_interaction.response.deferred, [])
        self.assertEqual(len(reading_interaction.response.edits), 1)
        selected_view = reading_interaction.message.edits[-1]["view"]

        modal_interaction = FakeInteraction()
        _run(selected_view.custom_definition.callback(modal_interaction))
        modal = modal_interaction.response.modal
        self.assertEqual(modal.bundle_index, 0)
        self.assertEqual(modal.locked_part_of_speech, "Adjective")
        self.assertIsNone(modal.pos_input)
        modal.definition_input._value = "A reviewed inexpensive definition."
        modal.source_input._value = ""
        submit_interaction = FakeInteraction()
        with patch(
            "tests.helpers.selective_add_views.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(modal.on_submit(submit_interaction))

        self.assertEqual(submit_interaction.response.deferred, [])
        self.assertEqual(len(submit_interaction.response.edits), 1)
        enriched_view = submit_interaction.message.edits[-1]["view"]
        expected_note_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="adj",
            pinyin=selected_reading,
        )
        self.assertEqual(
            [
                entry.note_key
                for entry in enriched_view.preview.card_state_snapshot.unsplit_cards
            ],
            [expected_note_key],
        )
        self.assertEqual(
            enriched_view.selection.bundle_pronunciation_map,
            {0: selected_reading},
        )
        self.assertIn(
            f"Pinyin: `{selected_reading}`",
            submit_interaction.message.edits[-1]["embeds"][0].description,
        )

        add_interaction = FakeInteraction()
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add."
            "preview.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_confirmed(enriched_view).add_unsplit.callback(add_interaction))

        persisted = next(
            call[1][0] for call in factory.client.calls if call[0] == "add_notes"
        )
        self.assertEqual(persisted["fields"]["Pinyin"], selected_reading)
        self.assertEqual(persisted["fields"]["NoteKey"], expected_note_key)

    def test_definition_lookup_keeps_reviewed_reading_through_target_and_write(
        self,
    ) -> None:
        selected_reading = "pi\u00e1ny\u00ed"
        selected = {0: selected_reading}
        expected_note_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="adjective",
            pinyin=selected_reading,
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(expected_note_key,))
        workflow = _workflow(
            language_pack=MultiReadingSenseLanguagePack(),
            definition_lookup_provider=FakeDefinitionLookupProvider(
                replace(
                    _definition_lookup_result(),
                    part_of_speech="Adjective",
                )
            ),
            client_factory=factory,
        )

        container = FakeContainer(workflow=workflow)
        context = _context()
        enriched = lookup_definition_for_request(
            container,
            context,
            replace(
                _ready_preview(workflow.preview, TERM),
                profile_id=context.profile_id or "",
            ),
            bundle_pronunciations=selected,
        )
        enriched = workflow.preview.refresh_card_states(
            enriched, bundle_pronunciations=selected,
        )

        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in enriched.card_state_snapshot.unsplit_cards
            ],
            [(expected_note_key, SelectiveCardState.EXISTING_UNSUSPENDED)],
        )
        payload = selective_preview_payload_with_pronunciations(
            enriched,
            selected,
        )
        self.assertIn(
            f"Pinyin: `{selected_reading}`",
            payload.embeds[0].description,
        )

        summary = upsert_definition_lookup_for_request(
            container,
            context,
            enriched,
            bundle_pronunciations=selected,
        )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        candidate = summary.candidates[0]
        self.assertEqual(candidate.fields["Pinyin"], selected_reading)
        self.assertEqual(candidate.fields["NoteKey"], expected_note_key)
        self.assertFalse(
            any(call[0] == "add_notes" for call in factory.client.calls)
        )

    def test_unsplit_pronunciation_controls_name_each_pos_card(self) -> None:
        workflow = _workflow(language_pack=MultiReadingSenseLanguagePack())
        preview = _ready_preview(workflow.preview, TERM)
        bundle = preview.bundles[0]
        preview = replace(
            preview,
            bundles=tuple(
                replace(
                    bundle,
                    part_of_speech_key=pos_label.casefold(),
                    part_of_speech_label=pos_label,
                )
                for pos_label in ("Adj", "Noun", "Verb")
            ),
        )

        view = _preview_view(object(), _context(), preview)
        menus = [
            child
            for child in view.children
            if isinstance(child, BundlePronunciationMenu)
        ]

        self.assertEqual(
            [menu.placeholder for menu in menus],
            [
                "Adj card - choose pinyin",
                "Noun card - choose pinyin",
                "Verb card - choose pinyin",
            ],
        )
        self.assertEqual(
            [[option.label for option in menu.options] for menu in menus],
            [
                [f"{pos_label} - pi\u00e1nyi", f"{pos_label} - pi\u00e1ny\u00ed"]
                for pos_label in ("Adj", "Noun", "Verb")
            ],
        )

    def test_pronunciation_controls_use_the_preview_language_label(self) -> None:
        workflow = _workflow(language_pack=MultiReadingSenseLanguagePack())
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            pronunciation_label="Kana",
        )
        option = preview.options[0]

        preview_menu = _select(
            _preview_view(object(), _context(), preview),
            BundlePronunciationMenu,
        )
        example_menu = _select(
            _example_view(
                object(),
                _context(),
                preview,
                (option.option_id,),
                {option.option_id: ()},
            ),
            SensePronunciationMenu,
        )

        self.assertEqual(
            preview_menu.placeholder,
            "Adjective card - choose kana",
        )
        self.assertEqual(
            example_menu.placeholder,
            "Choose kana for this sense...",
        )

    def test_selected_reading_drives_existing_note_detection(self) -> None:
        selected_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="adj",
            pinyin="pi\u00e1ny\u00ed",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(selected_key,))
        workflow = _workflow(
            language_pack=MultiReadingSenseLanguagePack(),
            client_factory=factory,
        )
        preview = _ready_preview(workflow.preview, TERM)
        option = preview.options[0]
        example = SelectiveExampleCandidate(
            "b0:s1:c0",
            EXAMPLE_TEXT,
            "",
            "General",
            "general",
            "corpus",
            "GEN",
        )

        summary = workflow.split.upsert_split_selection(
            preview,
            {option.option_id: example},
            user_id=123,
            guild_id=456,
            sense_pronunciations={option.option_id: "pi\u00e1ny\u00ed"},
        )

        self.assertEqual(summary.updated, 1)
        self.assertEqual(summary.added, 0)
        self.assertIn(("update_note_fields", 100, selected_key), factory.client.calls)

    def test_alternate_form_unsplit_uses_confirmed_preview_without_requery(
        self,
    ) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, "patch")
        expected = object()

        with (
            patch(
                "anki_builder_app.deck_content.workflows.selective_add_unsplit.build_candidates_for_term",
                return_value=[],
            ) as build,
            patch(
                "anki_builder_app.deck_content.workflows.selective_add_unsplit.upsert_candidate_results",
                return_value=expected,
            ) as upsert,
        ):
            result = workflow.unsplit.upsert_unsplit(
                preview,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )

        self.assertIs(result, expected)
        self.assertEqual(build.call_args.args[0], "patch")
        self.assertEqual(build.call_args.args[1].requested_term, "patch")
        self.assertEqual(build.call_args.args[1].match.matched_term, "patch")
        self.assertEqual(upsert.call_args.args[0], ["patch"])

    def test_same_form_note_key_equivalence_covers_legacy_empty_secondary_slot(
        self,
    ) -> None:
        canonical_base = build_base_note_key(
            trad=SAME_FORM_TERM,
            simp=SAME_FORM_TERM,
            pos_key="verb",
            pinyin=SAME_FORM_PINYIN,
        )
        legacy_base = build_base_note_key(
            trad=SAME_FORM_TERM,
            simp="",
            pos_key="verb",
            pinyin=SAME_FORM_PINYIN,
        )
        duplicate_slot_base = NOTE_KEY_SEPARATOR.join(
            [SAME_FORM_TERM, SAME_FORM_TERM, "verb", SAME_FORM_PINYIN]
        )

        self.assertEqual(canonical_base, legacy_base)
        self.assertEqual(
            set(equivalent_base_note_keys(canonical_base)),
            {legacy_base, duplicate_slot_base},
        )
        self.assertEqual(
            set(equivalent_sense_note_keys(build_sense_note_key(canonical_base, 1))),
            {
                build_sense_note_key(legacy_base, 1),
                build_sense_note_key(duplicate_slot_base, 1),
            },
        )

    def test_fetch_examples_uses_broader_edit_sources_and_builds_split_candidate(
        self,
    ) -> None:
        corpus_provider = FakeCorpusProvider(
            (
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="I agree with this view.",
                    source="MNBVC",
                    source_id="mnbvc",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class="batch_background",
                    requires_review_before_auto_apply=True,
                ),
            )
        )
        workflow = _workflow(corpus_provider=corpus_provider)

        preview = _ready_preview(workflow.preview, TERM)
        examples = workflow.examples.fetch_examples(preview, ("b0:s1",))

        self.assertEqual(len(preview.options), 2)
        self.assertIs(preview.options[0].card_state, SelectiveCardState.NEW)
        self.assertEqual(
            corpus_provider.calls[0].enabled_source_ids, frozenset({"general", "mnbvc"})
        )
        selected_example = examples["b0:s1"][0]
        self.assertEqual(selected_example.text, EXAMPLE_TEXT)
        self.assertEqual(selected_example.example_source, "corpus")
        self.assertEqual(selected_example.example_flag, "MNBVC")

        built = workflow.split._build_split_candidate(  # noqa: SLF001 - service-level contract test
            preview,
            "b0:s1",
            selected_example,
            user_id=123,
            guild_id=456,
        )

        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        self.assertEqual(built.base_note_key, base_key)
        self.assertEqual(built.candidate.note_key, build_sense_note_key(base_key, 1))
        self.assertEqual(built.candidate.fields["NoteKey"], built.candidate.note_key)
        self.assertIn(SENSE_SPLIT_TAG, built.candidate.tags)
        self.assertEqual(built.candidate.fields["ExampleFlag"], "MNBVC")
        self.assertEqual(built.candidate.fields["ExampleSource"], "corpus")
        self.assertEqual(built.candidate.pronunciation, "ren4 tong2")
        self.assertEqual(built.candidate.pronunciation_label, "Pinyin")

    def test_fetch_examples_reuses_same_pos_lookup_for_sibling_senses(self) -> None:
        corpus_provider = FakeCorpusProvider(
            (
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="I agree with this view.",
                    source="MNBVC",
                    source_id="mnbvc",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class="batch_background",
                    requires_review_before_auto_apply=True,
                ),
            )
        )
        workflow = _workflow(corpus_provider=corpus_provider)
        preview = _ready_preview(workflow.preview, TERM)

        examples = workflow.examples.fetch_examples(preview, ("b0:s1", "b0:s2"))

        self.assertEqual(len(corpus_provider.calls), 1)
        self.assertEqual(corpus_provider.calls[0].pos, "Verb")
        self.assertEqual(examples["b0:s1"][0].option_id, "b0:s1:c0")
        self.assertEqual(examples["b0:s2"][0].option_id, "b0:s2:c0")
        self.assertEqual(examples["b0:s1"][0].text, EXAMPLE_TEXT)
        self.assertEqual(examples["b0:s2"][0].text, EXAMPLE_TEXT)

    def test_japanese_split_candidate_persists_example_translation(self) -> None:
        corpus_provider = FakeCorpusProvider(
            (
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="I agree with this view.",
                    source="MNBVC",
                    source_id="mnbvc",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class="batch_background",
                    requires_review_before_auto_apply=True,
                ),
            )
        )
        workflow = _workflow(
            corpus_provider=corpus_provider,
            card_template=JapaneseVocabTemplate(),
        )
        preview = _ready_preview(workflow.preview, TERM)
        selected = workflow.examples.fetch_examples(
            preview,
            ("b0:s1",),
        )["b0:s1"][0]

        built = workflow.split._build_split_candidate(  # noqa: SLF001
            preview,
            "b0:s1",
            selected,
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(
            built.candidate.fields["ExampleTranslation"],
            "I agree with this view.",
        )

    def test_japanese_raw_pos_key_is_previewed_and_updated_without_duplicate(
        self,
    ) -> None:
        term = "\u52c9\u5f37"
        reading = "\u3079\u3093\u304d\u3087\u3046"
        raw_note_key = NOTE_KEY_SEPARATOR.join(
            (term, reading, "noun_suru_verb", reading)
        )
        raw_sense_key = build_sense_note_key(raw_note_key, 1)
        self.assertIn(raw_note_key, equivalent_base_note_keys(raw_note_key))
        self.assertIn(raw_sense_key, equivalent_sense_note_keys(raw_sense_key))
        factory = FakeAnkiClientFactory(existing_note_keys=(raw_note_key,))
        workflow = _workflow(
            language_pack=japanese_language_pack(),
            card_template=JapaneseVocabTemplate(),
            client_factory=factory,
        )

        preview = _ready_preview(workflow.preview, term)

        self.assertTrue(
            all(option.base_note_key == raw_note_key for option in preview.options)
        )
        self.assertEqual(
            [option.note_key for option in preview.options],
            [
                (
                    build_sense_note_key(raw_note_key, option.sense_index)
                    if len(preview.options) > 1
                    else raw_note_key
                )
                for option in preview.options
            ],
        )
        self.assertEqual(
            [
                (entry.note_key, entry.card_state)
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [(raw_note_key, SelectiveCardState.EXISTING_UNSUSPENDED)],
        )
        rendered = selective_preview_payload(preview)
        self.assertIn(
            "Existing \u00b7 Unsuspended",
            "\n".join(
                field.value for field in rendered.embeds[0].fields
            ),
        )

        summary = workflow.unsplit.upsert_unsplit(
            preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        self.assertEqual(summary.candidates[0].note_key, raw_note_key)
        self.assertEqual(factory.client.fields_by_note[100]["NoteKey"], raw_note_key)
        self.assertFalse(
            any(call[0] == "add_notes" for call in factory.client.calls)
        )

    def test_preview_marks_existing_strict_siblings(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        existing_key = build_sense_note_key(base_key, 1)
        workflow = _workflow(existing_note_keys=(existing_key,))

        preview = _ready_preview(workflow.preview, TERM)

        self.assertEqual(
            [option.card_state for option in preview.options],
            [SelectiveCardState.EXISTING_UNSUSPENDED, SelectiveCardState.NEW],
        )
        self.assertEqual(preview.options[0].note_key, existing_key)
        self.assertTrue(preview.options[0].card_state.exists)
        self.assertFalse(preview.options[1].card_state.exists)
        self.assertFalse(preview.has_existing_unsplit_cards)
        self.assertFalse(preview.card_state_snapshot.existing_unsplit_cards)
        self.assertTrue(preview.has_existing_split_cards)
        payload = selective_preview_payload(preview)
        self.assertIn(
            "already has sense-split cards",
            payload.embeds[0].description,
        )
        view = _preview_view(object(), _context(), preview)
        self.assertTrue(_button(view, "Use Split by meaning").disabled)
        self.assertFalse(_button(view, "Split by meaning").disabled)

    def test_preview_classifies_suspended_mixed_and_cardless_existing_notes(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        existing_key = build_sense_note_key(base_key, 1)

        suspended_factory = FakeAnkiClientFactory(
            existing_note_keys=(existing_key,)
        )
        suspended_factory.client.suspended_card_ids.add(200)
        suspended = _ready_preview(_workflow(client_factory=suspended_factory).preview, TERM)
        self.assertIs(
            suspended.options[0].card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )

        mixed_factory = FakeAnkiClientFactory(existing_note_keys=(existing_key,))
        mixed_factory.client.card_ids_by_note[100] = [200, 201]
        mixed_factory.client.suspended_card_ids.add(201)
        mixed = _ready_preview(_workflow(client_factory=mixed_factory).preview, TERM)
        self.assertIs(
            mixed.options[0].card_state,
            SelectiveCardState.EXISTING_MIXED,
        )

        cardless_factory = FakeAnkiClientFactory(
            existing_note_keys=(existing_key,)
        )
        cardless_factory.client.card_ids_by_note[100] = []
        cardless = _ready_preview(_workflow(client_factory=cardless_factory).preview, TERM)
        self.assertIs(
            cardless.options[0].card_state,
            SelectiveCardState.EXISTING_NO_CARDS,
        )

    def test_preview_keeps_existing_direct_unsplit_state_separate_from_senses(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        cases = (
            (
                "unsuspended",
                [200],
                set(),
                SelectiveCardState.EXISTING_UNSUSPENDED,
                "Existing · Unsuspended",
            ),
            (
                "suspended",
                [200],
                {200},
                SelectiveCardState.EXISTING_SUSPENDED,
                "Existing · Suspended",
            ),
            (
                "mixed",
                [200, 201],
                {201},
                SelectiveCardState.EXISTING_MIXED,
                "Existing · Mixed",
            ),
            (
                "no-cards",
                [],
                set(),
                SelectiveCardState.EXISTING_NO_CARDS,
                "Existing · No cards",
            ),
        )

        for name, card_ids, suspended_ids, expected_state, expected_label in cases:
            with self.subTest(name=name):
                factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
                factory.client.card_ids_by_note[100] = card_ids
                factory.client.suspended_card_ids.update(suspended_ids)
                preview = _ready_preview(_workflow(client_factory=factory).preview, TERM)
                payload = selective_preview_payload(preview)
                view = _preview_view(object(), _context(), preview)

                self.assertTrue(
                    all(
                        option.card_state is SelectiveCardState.NEW
                        for option in preview.options
                    )
                )
                self.assertEqual(
                    [
                        entry.card_state
                        for entry in preview.card_state_snapshot.unsplit_cards
                    ],
                    [expected_state],
                )
                self.assertIn(
                    expected_label,
                    next(
                        field.value
                        for field in payload.embeds[0].fields
                        if field.name == "Direct Unsplit Targets"
                    ),
                )
                expected_button = (
                    "Keep as one card"
                    if expected_state is SelectiveCardState.EXISTING_NO_CARDS
                    else "Keep as one card"
                )
                self.assertIn(expected_button, _buttons_by_label(view))
                self.assertTrue(_button(view, "Split by meaning").disabled)

    def test_preview_blocks_hybrid_unsplit_and_strict_family_conflict(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        strict_key = build_sense_note_key(base_key, 1)
        factory = FakeAnkiClientFactory(
            existing_note_keys=(base_key, strict_key)
        )
        factory.client.suspended_card_ids.add(200)
        preview = _ready_preview(_workflow(client_factory=factory).preview, TERM)
        payload = selective_preview_payload(preview)
        view = _preview_view(object(), _context(), preview)

        self.assertTrue(preview.has_existing_unsplit_cards)
        self.assertTrue(preview.has_existing_split_cards)
        self.assertIs(
            preview.options[0].card_state,
            SelectiveCardState.EXISTING_UNSUSPENDED,
        )
        self.assertIs(
            preview.card_state_snapshot.unsplit_cards[0].card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertEqual(payload.content, f"Review {TERM}")
        self.assertIn("Conflicting unsplit and sense-split", payload.embeds[0].description)
        self.assertIn("`/edit`", payload.embeds[0].description)
        self.assertTrue(_button(view, "Use /edit").disabled)
        self.assertTrue(_button(view, "Split by meaning").disabled)

    def test_existing_states_are_read_once_and_route_auto_split_to_manual(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        existing_key = build_sense_note_key(base_key, 1)
        factory = FakeAnkiClientFactory(existing_note_keys=(existing_key,))
        factory.client.suspended_card_ids.add(200)
        workflow = _workflow(client_factory=factory)
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
        )
        exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(
                True,
                frozenset({123}),
                "http://ollama",
                Path("/hanlp"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            ),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )

        view = _sense_view(
            FakeContainer(workflow=workflow, exposure=exposure),
            _context(),
            preview,
        )

        self.assertEqual(
            [
                call
                for call in factory.client.calls
                if call[0] == "are_cards_suspended"
            ],
            [("are_cards_suspended", (200,))],
        )
        self.assertIn(
            "Verb sense 1: [Existing · Suspended]",
            _field(selective_preview_payload(preview), "Senses").value,
        )
        self.assertNotIn("Review Auto-Split", _buttons_by_label(view))
        self.assertIn("Continue", _buttons_by_label(view))

    def test_unsplit_write_rechecks_and_rejects_existing_split_siblings(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        existing_key = build_sense_note_key(base_key, 1)
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory)
        preview = _ready_preview(workflow.preview, TERM)
        self.assertFalse(preview.has_existing_split_cards)

        factory.client.existing_note_keys = (existing_key,)

        with self.assertRaisesRegex(
            SelectiveCardStateDriftError,
            "expected new, found an existing note",
        ):
            workflow.unsplit.upsert_unsplit(
                preview,
                bundle_pronunciations={},
                user_id=123,
                guild_id=456,
            )
        self.assertFalse(
            any(
                call[0] in {"add_notes", "update_note_fields"}
                for call in factory.client.calls
            )
        )

    def test_preview_marks_existing_same_form_unsplit_legacy_keys(self) -> None:
        existing_adj = build_base_note_key(
            trad=SAME_FORM_TERM,
            simp="",
            pos_key="adj",
            pinyin=SAME_FORM_PINYIN,
        )
        existing_verb = build_base_note_key(
            trad=SAME_FORM_TERM,
            simp="",
            pos_key="verb",
            pinyin=SAME_FORM_PINYIN,
        )
        workflow = _workflow(
            existing_note_keys=(existing_adj, existing_verb),
            language_pack=SameFormSelectiveLanguagePack(),
        )

        preview = _ready_preview(workflow.preview, SAME_FORM_TERM)

        self.assertEqual(
            [option.pos_key for option in preview.options], ["adj", "verb"]
        )
        self.assertEqual(
            [option.card_state for option in preview.options],
            [
                SelectiveCardState.EXISTING_UNSUSPENDED,
                SelectiveCardState.EXISTING_UNSUSPENDED,
            ],
        )
        self.assertFalse(preview.has_existing_split_cards)
        self.assertEqual(
            [option.note_key for option in preview.options],
            [
                build_base_note_key(
                    trad=SAME_FORM_TERM,
                    simp=SAME_FORM_TERM,
                    pos_key="adj",
                    pinyin=SAME_FORM_PINYIN,
                ),
                build_base_note_key(
                    trad=SAME_FORM_TERM,
                    simp=SAME_FORM_TERM,
                    pos_key="verb",
                    pinyin=SAME_FORM_PINYIN,
                ),
            ],
        )
        self.assertTrue(all(option.card_state.exists for option in preview.options))
        payload = selective_preview_payload(preview)
        view = _preview_view(object(), _context(), preview)
        self.assertEqual(payload.content, f"Update {SAME_FORM_TERM}")
        self.assertIn("update the existing card", payload.embeds[0].description)
        self.assertIn("Keep meanings together", _buttons_by_label(view))

    def test_upsert_split_selection_updates_existing_and_adds_new_siblings(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        existing_key = build_sense_note_key(base_key, 1)
        factory = FakeAnkiClientFactory(existing_note_keys=(existing_key,))
        factory.client.suspended_card_ids.add(200)
        corpus_provider = FakeCorpusProvider(
            (
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="I agree with this view.",
                    source="MNBVC",
                    source_id="mnbvc",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class="batch_background",
                    requires_review_before_auto_apply=True,
                ),
            )
        )
        workflow = _workflow(client_factory=factory, corpus_provider=corpus_provider)
        preview = _ready_preview(workflow.preview, TERM)
        examples = workflow.examples.fetch_examples(preview, ("b0:s1", "b0:s2"))

        summary = workflow.split.upsert_split_selection(
            preview,
            {
                "b0:s1": examples["b0:s1"][0],
                "b0:s2": examples["b0:s2"][0],
            },
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(summary.updated, 1)
        self.assertEqual(summary.added, 1)
        self.assertIs(
            preview.options[0].card_state,
            SelectiveCardState.EXISTING_SUSPENDED,
        )
        self.assertIn(200, factory.client.suspended_card_ids)
        self.assertFalse(
            any(call[0] == "unsuspend_cards" for call in factory.client.calls)
        )
        self.assertIn(("update_note_fields", 100, existing_key), factory.client.calls)
        added_payload = next(
            call[1][0] for call in factory.client.calls if call[0] == "add_notes"
        )
        self.assertEqual(
            added_payload["fields"]["NoteKey"], build_sense_note_key(base_key, 2)
        )

    def test_manual_split_partial_add_is_blocked_without_collection_upload(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        positioning = FakePositioningService()
        positioning.fail_frequency = True
        workflow = _workflow(
            client_factory=factory,
            positioning_service=positioning,
        )
        preview = _ready_preview(workflow.preview, TERM)
        examples = {
            option_id: SelectiveExampleCandidate(
                f"{option_id}:c0",
                EXAMPLE_TEXT,
                "",
                "General",
                "general",
                "corpus",
                "BWB",
            )
            for option_id in ("b0:s1", "b0:s2")
        }

        with self.assertRaises(MutationRecoveryRequiredError) as raised:
            workflow.split.upsert_split_selection(
                preview,
                examples,
                user_id=123,
                guild_id=456,
            )

        self.assertIn("add_notes", [call[0] for call in factory.client.calls])
        self.assertEqual(factory.client.sync_full_calls, 1)
        self.assertEqual(workflow.sync_coordinator.block_calls, 1)
        self.assertEqual(workflow.sync_coordinator.complete_calls, 0)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )
        self.assertIn("Do not retry", str(raised.exception))

    def test_manual_split_all_rejected_is_an_explicit_no_change_result(self) -> None:
        factory = FakeAnkiClientFactory()
        factory.client.can_add_results = [False, False]
        workflow = _workflow(client_factory=factory)
        preview = _ready_preview(workflow.preview, TERM)
        examples = {
            option_id: SelectiveExampleCandidate(
                f"{option_id}:c0",
                EXAMPLE_TEXT,
                "",
                "General",
                "general",
                "corpus",
                "BWB",
            )
            for option_id in ("b0:s1", "b0:s2")
        }

        summary = workflow.split.upsert_split_selection(
            preview,
            examples,
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 0)
        self.assertEqual(summary.rejected, 2)
        self.assertEqual(summary.mutation.commit_state, MutationCommitState.NO_CHANGES)
        self.assertEqual(workflow.sync_coordinator.arm_calls, 0)
        self.assertEqual(workflow.sync_coordinator.block_calls, 0)
        self.assertEqual(workflow.sync_coordinator.complete_calls, 1)
        self.assertEqual(factory.client.sync_full_calls, 1)
        self.assertNotIn("add_notes", [call[0] for call in factory.client.calls])

    def test_upsert_split_selection_applies_definition_override_to_one_sense(
        self,
    ) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        first = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "GEN"
        )
        second = SelectiveExampleCandidate(
            "b0:s2:c0",
            "\u4ed6\u8a8d\u540c\u9019\u7a2e\u8eab\u5206\u3002",
            "",
            "General",
            "general",
            "corpus",
            "GEN",
        )

        summary = workflow.split.upsert_split_selection(
            preview,
            {"b0:s1": first, "b0:s2": second},
            user_id=123,
            guild_id=456,
            definition_overrides={
                "b0:s2": DefinitionOverride(
                    definition="manual definition for the second sense",
                    source="custom",
                )
            },
        )

        self.assertEqual(summary.added, 2)
        by_note_key = {
            candidate.note_key: candidate for candidate in summary.candidates
        }
        first_candidate = by_note_key[preview.option_by_id("b0:s1").note_key]
        second_candidate = by_note_key[preview.option_by_id("b0:s2").note_key]
        self.assertNotIn("manual definition", first_candidate.fields["Definition"])
        self.assertIn(
            "manual definition for the second sense",
            second_candidate.fields["Definition"],
        )
        self.assertEqual(second_candidate.fields["DefinitionSource"], "custom")
        self.assertEqual(second_candidate.fields["DefinitionFlag"], "")

    def test_auto_split_selection_adds_active_and_suspends_unmatched_sibling(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        positioning = FakePositioningService()
        workflow = _workflow(
            client_factory=factory,
            positioning_service=positioning,
            owner_user_id=123,
        )
        preview = _ready_preview(workflow.preview, TERM)
        active = SelectiveExampleCandidate(
            "b0:s1:c0",
            EXAMPLE_TEXT,
            "",
            "General",
            "general",
            "corpus",
            "GEN",
        )

        summary = workflow.split.upsert_auto_split_selection(
            preview,
            {"b0:s1": active},
            dispositions=(
                AutoSplitSenseDispositionEntry(
                    "b0:s1", AutoSplitSenseDisposition.ACTIVE
                ),
                AutoSplitSenseDispositionEntry(
                    "b0:s2",
                    AutoSplitSenseDisposition.SUSPEND,
                    AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                ),
            ),
            user_id=123,
            guild_id=456,
        )

        self.assertEqual((summary.added, summary.suspended), (2, 1))
        self.assertEqual(len(positioning.frequency_calls), 1)
        self.assertEqual(len(positioning.frequency_calls[0]["targets"]), 1)
        self.assertEqual(summary.undo_receipt.suspended_card_ids, (201,))
        suspended = next(
            candidate
            for candidate in summary.candidates
            if SENSE_SPLIT_SUSPENDED_TAG in candidate.tags
        )
        self.assertEqual(suspended.fields["ExampleFrag"], "")
        self.assertTrue(
            {
                SENSE_SPLIT_UNRESOLVED_TAG,
                SENSE_SPLIT_NEEDS_CORPUS_TAG,
                SENSE_SPLIT_REVIEW_NEEDED_TAG,
                "sense-auto-split-reason::no_corpus_candidate",
            }.issubset(suspended.tags)
        )
        self.assertIn(("suspend_cards", (201,)), factory.client.calls)
        self.assertEqual(factory.client.suspended_card_ids, {201})
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual(
            {
                target.note_id: target.expected_suspended
                for target in condition.targets
            },
            {1000: False, 1001: True},
        )
        self.assertTrue(
            all(
                target.expected_deck_name == workflow.profile.deck_name
                for target in condition.targets
            )
        )
        journal = workflow.split.mutation_journal
        self.assertIsInstance(journal, FakeAutoSplitMutationJournal)
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        record = journal.record_by_id("selective-split-test")
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record.app_user_id, 1)
        self.assertEqual(
            record.payload,
            {
                "outcome": "committed",
                "created_note_count": 2,
                "created_card_count": 2,
                "suspended_card_count": 1,
            },
        )
        self.assertFalse(
            any(
                tag.startswith("sense_split_operation::")
                for tags in factory.client.tags_by_note.values()
                for tag in tags
            )
        )

    def test_auto_split_selection_can_explicitly_suspend_every_sense(self) -> None:
        factory = FakeAnkiClientFactory()
        positioning = FakePositioningService()
        workflow = _workflow(
            client_factory=factory,
            positioning_service=positioning,
            owner_user_id=123,
        )
        preview = _ready_preview(workflow.preview, TERM)

        summary = workflow.split.upsert_auto_split_selection(
            preview,
            {},
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    AutoSplitSenseDisposition.SUSPEND,
                    AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED,
                )
                for option in preview.options
            ),
            user_id=123,
            guild_id=456,
        )

        self.assertEqual((summary.added, summary.suspended), (2, 2))
        self.assertEqual(positioning.frequency_calls[0]["targets"], [])
        self.assertEqual(summary.undo_receipt.suspended_card_ids, (200, 201))
        self.assertEqual(factory.client.suspended_card_ids, {200, 201})
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual(
            {target.expected_suspended for target in condition.targets},
            {True},
        )
        self.assertTrue(
            all(
                candidate.fields["ExampleFrag"] == ""
                for candidate in summary.candidates
            )
        )

    def test_auto_split_receipt_failure_blocks_after_final_suspension(self) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        active = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "GEN"
        )

        with (
            patch(
                "anki_builder_app.deck_content.workflows.sense_split_cards."
                "build_note_cards_postcondition",
                side_effect=MutationPostconditionFormatError("malformed receipt"),
            ),
            self.assertRaises(AutoSplitRecoveryRequiredError) as raised,
        ):
            workflow.split.upsert_auto_split_selection(
                preview,
                {"b0:s1": active},
                dispositions=(
                    AutoSplitSenseDispositionEntry(
                        "b0:s1", AutoSplitSenseDisposition.ACTIVE
                    ),
                    AutoSplitSenseDispositionEntry(
                        "b0:s2",
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    ),
                ),
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(set(factory.client.fields_by_note), {1000, 1001})
        self.assertEqual(factory.client.suspended_card_ids, {201})
        self.assertEqual(workflow.sync_coordinator.complete_calls, 0)
        self.assertEqual(workflow.sync_coordinator.block_calls, 1)
        self.assertIs(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )

    def test_all_active_auto_split_uses_one_journaled_new_family_batch(self) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        examples = {
            option.option_id: SelectiveExampleCandidate(
                f"{option.option_id}:auto",
                f"reviewed sentence {option.sense_index}",
                "",
                "UNPC",
                "auto-split",
                "corpus",
                "UNPC",
            )
            for option in preview.options
        }
        factory.client.calls.clear()

        summary = workflow.split.upsert_auto_split_selection(
            preview,
            examples,
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    AutoSplitSenseDisposition.ACTIVE,
                )
                for option in preview.options
            ),
            user_id=123,
            guild_id=456,
        )

        self.assertEqual((summary.added, summary.updated, summary.suspended), (2, 0, 0))
        self.assertEqual(
            {
                (
                    candidate.fields["ExampleSource"],
                    candidate.fields["ExampleFlag"],
                )
                for candidate in summary.candidates
            },
            {("corpus", "UNPC")},
        )
        self.assertEqual(
            sum(call[0] == "add_notes" for call in factory.client.calls),
            1,
        )
        sync_indexes = [
            index
            for index, call in enumerate(factory.client.calls)
            if call[0] == "sync_full"
        ]
        self.assertEqual(len(sync_indexes), 2)
        self.assertLess(
            sync_indexes[0],
            next(
                index
                for index, call in enumerate(factory.client.calls)
                if call[0] == "ensure_ready"
            ),
        )
        self.assertGreater(
            sync_indexes[1],
            next(
                index
                for index, call in enumerate(factory.client.calls)
                if call[0] == "add_notes"
            ),
        )
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        record = journal.record_by_id("selective-split-test")
        self.assertIsNotNone(record)
        assert record is not None
        self.assertIs(record.phase, AutoSplitMutationPhase.COMMITTED)

    def test_human_selected_auto_split_fallback_persists_add_provenance(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        selection = _selection_with_human_reviewed_auto_split_fallback(preview)
        selected_option_id = selection.selected_option_ids[0]

        summary = workflow.split.upsert_auto_split_selection(
            preview,
            selection.selected_examples,
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    (
                        AutoSplitSenseDisposition.ACTIVE
                        if option.option_id == selected_option_id
                        else AutoSplitSenseDisposition.OMIT
                    ),
                    (
                        None
                        if option.option_id == selected_option_id
                        else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                    ),
                )
                for option in preview.options
            ),
            user_id=123,
            guild_id=456,
            sense_pronunciations=selection.pronunciation_selection_map,
        )

        self.assertEqual((summary.added, summary.updated), (1, 0))
        self.assertEqual(len(summary.candidates), 1)
        self.assertEqual(
            (
                summary.candidates[0].fields["ExampleSource"],
                summary.candidates[0].fields["ExampleFlag"],
            ),
            ("corpus", "UNPC"),
        )

    def test_auto_split_preflight_failure_prevents_writes_and_journal_prepare(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        factory.client.calls.clear()
        factory.client.pre_sync_error = ConnectionResetError("offline")

        with self.assertRaises(PreWriteSyncRetryableError):
            workflow.split.upsert_auto_split_selection(
                preview,
                {},
                dispositions=tuple(
                    AutoSplitSenseDispositionEntry(
                        option.option_id,
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    )
                    for option in preview.options
                ),
                user_id=123,
                guild_id=456,
            )

        self.assertEqual(factory.client.calls, [("sync_full",)])
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        self.assertEqual(journal.records, {})

    def test_auto_split_uses_write_deck_baseline_when_lookup_deck_differs(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(
            client_factory=factory,
            owner_user_id=123,
            lookup_deck_name="Chinese::Lookup",
        )
        preview = _ready_preview(workflow.preview, TERM)

        workflow.split.upsert_auto_split_selection(
            preview,
            {},
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    AutoSplitSenseDisposition.SUSPEND,
                    AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                )
                for option in preview.options
            ),
            user_id=123,
            guild_id=456,
        )

        targeted_queries = [
            call[2]["query"]
            for call in factory.client.calls
            if call[:2] == ("invoke", "findNotes")
            and "NoteKey:" in call[2].get("query", "")
        ]
        self.assertTrue(
            any('deck:"Chinese::Lookup"' in query for query in targeted_queries)
        )
        self.assertTrue(
            any('deck:"Chinese::Selected"' in query for query in targeted_queries)
        )
        self.assertFalse(
            any(call[0] == "build_note_index" for call in factory.client.calls)
        )

    def test_incomplete_family_journal_blocks_retry_before_anki_write(self) -> None:
        factory = FakeAnkiClientFactory()
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        journal.prepare(
            operation_id="previous-auto-split-operation",
            app_user_id=1,
            profile_id=workflow.profile.profile_id,
            entrypoint=AutoSplitMutationEntrypoint.SELECTIVE_ADD,
            payload={},
        )

        with self.assertRaisesRegex(
            AutoSplitRecoveryRequiredError,
            "requires recovery",
        ):
            workflow.split.upsert_auto_split_selection(
                preview,
                {},
                dispositions=tuple(
                    AutoSplitSenseDispositionEntry(
                        option.option_id,
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    )
                    for option in preview.options
                ),
                user_id=123,
                guild_id=456,
            )

        self.assertNotIn("add_notes", [call[0] for call in factory.client.calls])

    def test_auto_split_selection_deletes_whole_family_when_suspension_fails(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        factory.client.fail_suspend_cards = True
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        active = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "GEN"
        )

        with self.assertRaises(AutoSplitCompensatedError) as raised:
            workflow.split.upsert_auto_split_selection(
                preview,
                {"b0:s1": active},
                dispositions=(
                    AutoSplitSenseDispositionEntry(
                        "b0:s1", AutoSplitSenseDisposition.ACTIVE
                    ),
                    AutoSplitSenseDispositionEntry(
                        "b0:s2",
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    ),
                ),
                user_id=123,
                guild_id=456,
            )

        self.assertIn("retry", str(raised.exception).casefold())
        self.assertNotIn("suspend failed", str(raised.exception))
        self.assertEqual(factory.client.fields_by_note, {})
        self.assertIn(("delete_notes", (1000, 1001)), factory.client.calls)
        self.assertEqual(factory.client.sync_full_calls, 1)
        self.assertEqual(workflow.sync_coordinator.complete_calls, 1)
        self.assertEqual(workflow.sync_coordinator.block_calls, 0)

    def test_auto_split_selection_compensates_when_operation_tag_cleanup_fails(
        self,
    ) -> None:
        factory = FakeAnkiClientFactory()
        factory.client.fail_remove_tags = True
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)

        with self.assertRaises(AutoSplitCompensatedError) as raised:
            workflow.split.upsert_auto_split_selection(
                preview,
                {},
                dispositions=tuple(
                    AutoSplitSenseDispositionEntry(
                        option.option_id,
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    )
                    for option in preview.options
                ),
                user_id=123,
                guild_id=456,
            )

        self.assertNotIn("removeTags failed", str(raised.exception))
        self.assertEqual(factory.client.fields_by_note, {})
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        record = journal.record_by_id("selective-split-test")
        assert record is not None
        self.assertIs(record.phase, AutoSplitMutationPhase.COMMITTED)
        self.assertEqual(record.payload["outcome"], "compensated")
        self.assertEqual(
            set(record.payload),
            {
                "outcome",
                "created_note_count",
                "created_card_count",
                "suspended_card_count",
                "failure_type",
            },
        )

    def test_unsplit_write_uses_injected_add_card_example_provider(self) -> None:
        example_provider = FakeAddCardExampleProvider(
            LanguageExample(
                "provider sentence",
                "provider-source",
                "provider-flag",
            )
        )
        workflow = _workflow(example_provider=example_provider)

        preview = _ready_preview(workflow.preview, TERM)
        summary = workflow.unsplit.upsert_unsplit(
            preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=None,
        )

        self.assertEqual(summary.added, 1)
        self.assertEqual(len(example_provider.calls), 1)
        self.assertEqual(example_provider.calls[0]["term"], TERM)
        self.assertEqual(example_provider.calls[0]["pos_label"], "Verb")
        self.assertEqual(
            example_provider.calls[0]["definitions"],
            ("to approve or agree with", "to identify with"),
        )

    def test_llm_examples_require_explicit_generation_request(self) -> None:
        fallback_provider = FakeSenseFallbackProvider(
            generation=ExampleGenerationResult(
                status="ok",
                candidates=(
                    LlmGeneratedExampleCandidate(
                        zh="\u6211\u8a8d\u540c\u4f60\u7684\u5224\u65b7\u3002"
                    ),
                ),
            ),
            judgement=ExampleJudgementResult(
                status="ok",
                row_decision="llm_review_candidate",
                candidates=(
                    LlmJudgedExampleCandidate(
                        zh="\u6211\u8a8d\u540c\u4f60\u7684\u5224\u65b7\u3002",
                        decision="review_candidate",
                        sense_match_score=0.9,
                        pos_match_score=0.9,
                        naturalness_score=0.9,
                        study_value_score=0.8,
                        ambiguity_score=0.1,
                    ),
                ),
            ),
        )
        workflow = _workflow(sense_fallback_provider=fallback_provider)
        preview = _ready_preview(workflow.preview, TERM)

        examples = workflow.examples.fetch_examples(preview, ("b0:s1",))

        self.assertEqual(examples["b0:s1"], ())
        self.assertEqual(fallback_provider.generation_calls, [])
        generated = workflow.examples.generate_llm_examples(preview, "b0:s1")
        self.assertEqual(generated[0].example_source, "llm")
        self.assertEqual(generated[0].example_flag, "LLM-generated")
        self.assertEqual(len(fallback_provider.generation_calls), 1)
        self.assertEqual(len(fallback_provider.judgement_calls), 1)

    def test_example_lookup_loading_payload_names_wide_source_scope(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        payload = selective_example_lookup_loading_payload(preview, ("b0:s1", "b0:s2"))

        self.assertEqual(payload.content, "Looking up examples for 2 selected senses.")
        self.assertIn("Looking Up Examples", payload.embeds[0].title)
        self.assertIn(TERM, payload.embeds[0].title)
        self.assertIn("Pinyin: `ren4 tong2`", payload.embeds[0].description)
        self.assertIn(
            "All enabled /edit example sources", payload.embeds[0].fields[0].value
        )

    def test_llm_example_loading_payload_names_target_sense(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        payload = selective_llm_example_loading_payload(preview, preview.options[0])

        self.assertEqual(payload.content, "Generating examples… You can choose a sentence when they are ready.")
        self.assertIn("Generating examples…", payload.embeds[0].title)
        self.assertIn(TERM, payload.embeds[0].title)
        self.assertIn("Pinyin: `ren4 tong2`", payload.embeds[0].description)
        self.assertIn("Verb sense 1", payload.embeds[0].description)

    def test_split_add_loading_payload_names_write_progress(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        payload = selective_split_add_loading_payload(preview, ("b0:s1", "b0:s2"))

        self.assertEqual(payload.content, "Adding 2 split cards.")
        self.assertIn("Adding Split Cards", payload.embeds[0].title)
        self.assertIn(TERM, payload.embeds[0].title)
        self.assertIn("Pinyin: `ren4 tong2`", payload.embeds[0].description)
        self.assertIn("Writing 2 selected split cards", payload.embeds[0].description)

    def test_existing_split_loading_and_action_copy_are_explicit(self) -> None:
        workflow = _workflow()
        base = _ready_preview(workflow.preview, TERM)
        preview = replace(
            base,
            options=(
                replace(
                    base.options[0],
                    card_state=SelectiveCardState.EXISTING_SUSPENDED,
                ),
                base.options[1],
            ),
        )

        payload = selective_split_add_loading_payload(
            preview, ("b0:s1", "b0:s2")
        )
        view = _example_view(
            object(),
            object(),
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (), "b0:s2": ()},
        )

        self.assertEqual(payload.content, "Saving 2 split cards.")
        self.assertIn("Saving Split Cards", payload.embeds[0].title)
        self.assertIn(
            "Existing suspended cards remain suspended",
            payload.embeds[0].description,
        )
        self.assertIn(
            "Existing · Suspended",
            view.current_payload().embeds[0].description,
        )
        self.assertIn("Review cards", _buttons_by_label(view))

    def test_example_selection_has_symmetric_previous_next_navigation(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        first_view = _example_view(
            object(),
            object(),
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (), "b0:s2": ()},
            index=0,
        )
        last_view = _example_view(
            object(),
            object(),
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (), "b0:s2": ()},
            index=1,
        )

        first_buttons = _buttons_by_label(first_view)
        last_buttons = _buttons_by_label(last_view)
        self.assertIn("Next", first_buttons)
        self.assertTrue(first_buttons["Previous"].disabled)
        self.assertFalse(first_buttons["Next"].disabled)
        self.assertFalse(last_buttons["Previous"].disabled)
        self.assertTrue(last_buttons["Next"].disabled)
        self.assertEqual(first_buttons["Custom Example"].row, 2)
        self.assertEqual(first_buttons["Generate examples"].row, 2)
        self.assertEqual(first_buttons["Review cards"].row, 2)

    def test_custom_example_candidate_uses_edit_style_source_metadata(self) -> None:
        candidate = custom_selective_example_candidate(
            "b0:s1",
            "  \u6211\u8a8d\u540c\u9019\u500b\u8aaa\u6cd5\u3002  ",
            "personal note",
        )

        self.assertEqual(candidate.option_id, "b0:s1:custom")
        self.assertEqual(
            candidate.text, "\u6211\u8a8d\u540c\u9019\u500b\u8aaa\u6cd5\u3002"
        )
        self.assertEqual(candidate.source_label, "personal note")
        self.assertEqual(candidate.source_filter, "custom")
        self.assertEqual(candidate.example_source, "personal note")
        self.assertEqual(candidate.example_flag, "")

    def test_preview_payload_groups_senses_and_handles_disabled_preview(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        payload = selective_preview_payload(preview)

        self.assertEqual(payload.content, f"Add {TERM}")
        self.assertIn(SECONDARY, payload.embeds[0].title)
        self.assertIn("Pinyin: `ren4 tong2`", payload.embeds[0].description)
        self.assertIn("Choose how to add this card.", payload.embeds[0].description)
        self.assertIn("Verb sense 1: [New]", _field(payload, "Senses").value)

        disabled = _ready_preview(workflow.preview, "patch")
        disabled_payload = selective_preview_payload(disabled)

        self.assertIn("Pinyin: `ren4 tong2`", disabled_payload.embeds[0].description)
        self.assertIn(disabled.disabled_reason, disabled_payload.embeds[0].description)
        self.assertIsNotNone(_field(disabled_payload, "Senses"))

    def test_sense_selection_payload_keeps_card_and_pinyin_context(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)

        payload = selective_sense_selection_payload(
            preview, content="Selected 1 sense(s)."
        )

        self.assertEqual(payload.content, "Selected 1 sense(s).")
        self.assertIn(TERM, payload.embeds[0].title)
        self.assertIn("Pinyin: `ren4 tong2`", payload.embeds[0].description)
        self.assertIn("Selected 1 sense(s).", payload.embeds[0].description)

    def test_select_labels_and_option_lookup_are_strict(self) -> None:
        workflow = _workflow(existing_note_keys=())
        preview = _ready_preview(workflow.preview, TERM)
        option = preview.options[0]
        example = SelectiveExampleCandidate(
            option_id="b0:s1:c0",
            text="x" * 140,
            translation="one",
            source_label="",
            source_filter="",
            example_source="corpus",
            example_flag="BWB",
        )

        self.assertEqual(
            sense_option_label(option),
            "New · Verb 1 · to approve or agree with",
        )
        self.assertEqual(sense_option_status(option), "New")
        self.assertEqual(len(example_option_label(example)), 100)
        self.assertEqual(
            example_option_description(example),
            "one | Source: BWB",
        )
        with self.assertRaises(KeyError):
            preview.option_by_id("missing")

    def test_direct_fetch_examples_for_option_uses_deduped_corpus_and_tatoeba(
        self,
    ) -> None:
        corpus_provider = FakeCorpusProvider(
            (
                CorpusExampleCandidate(
                    text="  ",
                    translation="",
                    source="General",
                    source_id="general",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="BWB",
                    source_type="sqlite_index",
                    latency_class="sync",
                    requires_review_before_auto_apply=False,
                ),
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="one",
                    source="General",
                    source_id="general",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="BWB",
                    source_type="sqlite_index",
                    latency_class="sync",
                    requires_review_before_auto_apply=False,
                ),
                CorpusExampleCandidate(
                    text=EXAMPLE_TEXT,
                    translation="duplicate",
                    source="MNBVC",
                    source_id="mnbvc",
                    lookup_term=TERM,
                    example_source="corpus",
                    example_flag="MNBVC",
                    source_type="local_mnbvc_index",
                    latency_class="batch_background",
                    requires_review_before_auto_apply=True,
                ),
            )
        )
        workflow = _workflow(
            corpus_provider=corpus_provider,
            tatoeba_provider=FakeContentExampleProvider(_example_result()),
        )
        preview = _ready_preview(workflow.preview, TERM)

        examples = workflow.examples.fetch_examples(
            preview, (preview.options[0].option_id,)
        )[preview.options[0].option_id]

        self.assertEqual(
            [example.text for example in examples],
            [
                EXAMPLE_TEXT,
                "\u4ed6\u5b8c\u5168\u8a8d\u540c\u9019\u500b\u6c7a\u5b9a\u3002",
            ],
        )
        self.assertEqual(examples[1].source_filter, "tatoeba")

    def test_upsert_split_selection_rejects_empty_selection_and_unsplit_conflict(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        workflow = _workflow(existing_note_keys=(base_key,))
        preview = _ready_preview(workflow.preview, TERM)
        payload = selective_preview_payload(preview)
        view = _preview_view(object(), _context(), preview)
        self.assertTrue(preview.has_existing_unsplit_cards)
        self.assertTrue(
            all(
                option.card_state is SelectiveCardState.NEW
                for option in preview.options
            )
        )
        self.assertEqual(
            [
                entry.card_state
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [SelectiveCardState.EXISTING_UNSUSPENDED],
        )
        self.assertIn("update the existing card", payload.embeds[0].description)
        self.assertIn("`/edit`", payload.embeds[0].description)
        self.assertIn(
            "Existing · Unsuspended",
            next(
                field.value
                for field in payload.embeds[0].fields
                if field.name == "Direct Unsplit Targets"
            ),
        )
        self.assertIn("Keep as one card", _buttons_by_label(view))
        self.assertTrue(_button(view, "Split by meaning").disabled)
        example = SelectiveExampleCandidate(
            option_id="b0:s1:c0",
            text=EXAMPLE_TEXT,
            translation="",
            source_label="General",
            source_filter="general",
            example_source="corpus",
            example_flag="BWB",
        )

        with self.assertRaisesRegex(ValueError, "select at least one sense"):
            workflow.split.upsert_split_selection(
                preview, {}, user_id=123, guild_id=456
            )
        with self.assertRaisesRegex(ValueError, "existing unsplit card found"):
            workflow.split.upsert_split_selection(
                preview, {"b0:s1": example}, user_id=123, guild_id=456
            )

    def test_upsert_split_selection_updates_equivalent_same_form_single_sense_card(
        self,
    ) -> None:
        existing_verb = build_base_note_key(
            trad=SAME_FORM_TERM,
            simp="",
            pos_key="verb",
            pinyin=SAME_FORM_PINYIN,
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(existing_verb,))
        workflow = _workflow(
            client_factory=factory,
            language_pack=SameFormSelectiveLanguagePack(),
        )
        preview = _ready_preview(workflow.preview, SAME_FORM_TERM)
        example = SelectiveExampleCandidate(
            option_id="b1:s1:c0",
            text=SAME_FORM_TERM,
            translation="",
            source_label="General",
            source_filter="general",
            example_source="corpus",
            example_flag="BWB",
        )

        summary = workflow.split.upsert_split_selection(
            preview, {"b1:s1": example}, user_id=123, guild_id=456
        )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        self.assertIn(
            (
                "update_note_fields",
                100,
                build_base_note_key(
                    trad=SAME_FORM_TERM,
                    simp=SAME_FORM_TERM,
                    pos_key="verb",
                    pinyin=SAME_FORM_PINYIN,
                ),
            ),
            factory.client.calls,
        )

    def test_schedule_summary_detects_studied_existing_cards(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(
            existing_note_keys=(base_key,),
            cards_info_rows=(
                {
                    "cardId": 200,
                    "queue": 2,
                    "type": 2,
                    "interval": 14,
                    "reps": 9,
                    "lapses": 1,
                },
            ),
        )
        workflow = _workflow(client_factory=factory)
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="test-revision",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        summary = workflow.preview.schedule_summary_for_state(state)

        self.assertTrue(summary.studied)
        self.assertEqual(summary.card_ids, (200,))
        self.assertEqual(summary.total_reps, 9)
        self.assertEqual(summary.max_interval, 14)
        self.assertEqual(summary.due_count, 1)

    def test_rebuild_preview_separates_unsplit_source_from_new_split_targets(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        factory.client.suspended_card_ids.add(200)
        workflow = _workflow(client_factory=factory)
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="test-revision",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        preview = workflow.preview.build_rebuild_preview(state)

        self.assertTrue(
            all(
                option.card_state is SelectiveCardState.NEW
                for option in preview.options
            )
        )
        self.assertEqual(
            [
                entry.card_state
                for entry in preview.card_state_snapshot.unsplit_cards
            ],
            [SelectiveCardState.EXISTING_SUSPENDED],
        )
        self.assertTrue(
            all(
                sense_option_label(option).startswith("New ·")
                for option in preview.options
            )
        )

    def test_rebuild_migration_preserves_selected_schedule_sense_and_omits_unselected(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        workflow = _workflow(client_factory=factory)
        preview = _ready_preview(workflow.preview, TERM)
        selected_example = SelectiveExampleCandidate(
            "b0:s2:c0",
            EXAMPLE_TEXT,
            "",
            "General",
            "general",
            "corpus",
            "BWB",
        )
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="test-revision",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
                "Image": '<img src="existing-back.png">',
                "ImageFront": '<img src="existing-front.png">',
                "AltForms": "old-alt",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        factory.client.tags_by_note[100] = ["favorite", "custom-user-tag"]
        state.revision = workflow.repository.note_revision(100)

        summary = workflow.split.migrate_unsplit_rebuild_selection(
            state,
            preview,
            {"b0:s2": selected_example},
            preserve_option_id="b0:s2",
            user_id=123,
            guild_id=456,
        )

        preserved_key = build_sense_note_key(base_key, 2)
        self.assertEqual(summary.updated, 1)
        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.total_candidates, 1)
        self.assertIn(("update_note_fields", 100, preserved_key), factory.client.calls)
        self.assertNotIn("add_notes", [call[0] for call in factory.client.calls])
        self.assertEqual(factory.client.fields_by_note[100]["NoteKey"], preserved_key)
        self.assertEqual(
            factory.client.fields_by_note[100]["Definition"], "1. to identify with"
        )
        self.assertEqual(
            factory.client.fields_by_note[100]["Image"], '<img src="existing-back.png">'
        )
        self.assertEqual(
            factory.client.fields_by_note[100]["ImageFront"],
            '<img src="existing-front.png">',
        )
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        self.assertEqual([target.note_id for target in condition.targets], [100])

    def test_rebuild_migration_adds_selected_siblings_and_blocks_existing_split_family(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        workflow = _workflow(client_factory=factory)
        preview = _ready_preview(workflow.preview, TERM)
        examples = {
            "b0:s1": SelectiveExampleCandidate(
                "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
            ),
            "b0:s2": SelectiveExampleCandidate(
                "b0:s2:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
            ),
        }
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="test-revision",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        factory.client.tags_by_note[100] = ["favorite", "custom-user-tag"]
        state.revision = workflow.repository.note_revision(100)

        summary = workflow.split.migrate_unsplit_rebuild_selection(
            state,
            preview,
            examples,
            preserve_option_id="b0:s2",
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(summary.updated, 1)
        self.assertEqual(summary.added, 1)
        added_payload = next(
            call[1][0] for call in factory.client.calls if call[0] == "add_notes"
        )
        self.assertEqual(
            added_payload["fields"]["NoteKey"], build_sense_note_key(base_key, 1)
        )
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        self.assertEqual(
            [target.note_id for target in condition.targets],
            [100, 1000],
        )

        conflict_key = build_sense_note_key(base_key, 1)
        conflict_workflow = _workflow(existing_note_keys=(base_key, conflict_key))
        conflict_preview = _ready_preview(conflict_workflow.preview, TERM)
        with self.assertRaisesRegex(ValueError, "existing split siblings"):
            conflict_workflow.split.migrate_unsplit_rebuild_selection(
                state,
                conflict_preview,
                {"b0:s2": examples["b0:s2"]},
                preserve_option_id="b0:s2",
                user_id=123,
                guild_id=456,
            )

    def test_auto_split_rebuild_can_preserve_and_suspend_every_sense(self) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        positioning = FakePositioningService()
        workflow = _workflow(
            client_factory=factory,
            positioning_service=positioning,
            owner_user_id=123,
        )
        preview = _ready_preview(workflow.preview, TERM)
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="test-revision",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        factory.client.tags_by_note[100] = [
            "favorite",
            "custom-user-tag",
            "has-sentence-audio",
            "pos::old",
            "date::2000-01-01",
            "sense-split-will-split",
            "sense-auto-split-reason::old_reason",
        ]
        state.revision = workflow.repository.note_revision(100)

        summary = workflow.split.migrate_unsplit_auto_split_selection(
            state,
            preview,
            {},
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    AutoSplitSenseDisposition.SUSPEND,
                    AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                )
                for option in preview.options
            ),
            preserve_option_id="b0:s1",
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(
            (summary.added, summary.updated, summary.suspended),
            (1, 1, 2),
        )
        self.assertEqual(positioning.frequency_calls[0]["targets"], [])
        self.assertEqual(factory.client.suspended_card_ids, {200, 201})
        self.assertEqual(
            factory.client.fields_by_note[100]["NoteKey"],
            build_sense_note_key(base_key, 1),
        )
        self.assertEqual(factory.client.fields_by_note[100]["ExampleFrag"], "")
        self.assertIn(SENSE_SPLIT_SUSPENDED_TAG, factory.client.tags_by_note[100])
        self.assertIn("favorite", factory.client.tags_by_note[100])
        self.assertIn("custom-user-tag", factory.client.tags_by_note[100])
        self.assertNotIn("has-sentence-audio", factory.client.tags_by_note[100])
        self.assertNotIn("pos::old", factory.client.tags_by_note[100])
        self.assertNotIn("date::2000-01-01", factory.client.tags_by_note[100])
        self.assertNotIn("sense-split-will-split", factory.client.tags_by_note[100])
        self.assertNotIn(
            "sense-auto-split-reason::old_reason",
            factory.client.tags_by_note[100],
        )
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        self.assertEqual(
            [target.note_id for target in condition.targets],
            [100, 1000],
        )
        assert condition is not None
        self.assertEqual(
            {
                target.note_id: target.expected_suspended
                for target in condition.targets
            },
            {100: True, 1000: True},
        )
        self.assertFalse(
            any(
                tag.startswith("sense_split_operation::")
                for tags in factory.client.tags_by_note.values()
                for tag in tags
            )
        )
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        record = journal.record_by_id("selective-split-test")
        assert record is not None
        self.assertEqual(
            record.payload,
            {
                "outcome": "committed",
                "created_note_count": 1,
                "created_card_count": 1,
                "suspended_card_count": 2,
                "preserved_note_id": 100,
            },
        )
        self.assertNotIn("preserved_fields", record.payload)
        self.assertNotIn("preserved_tags", record.payload)

    def test_human_selected_auto_split_fallback_persists_rebuild_provenance(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        workflow = _workflow(
            client_factory=factory,
            owner_user_id=123,
        )
        preview = _ready_preview(workflow.preview, TERM)
        selection = _selection_with_human_reviewed_auto_split_fallback(preview)
        selected_option_id = selection.selected_option_ids[0]
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        factory.client.tags_by_note[100] = ["favorite"]
        state.revision = workflow.repository.note_revision(100)

        summary = workflow.split.migrate_unsplit_auto_split_selection(
            state,
            preview,
            selection.selected_examples,
            dispositions=tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    (
                        AutoSplitSenseDisposition.ACTIVE
                        if option.option_id == selected_option_id
                        else AutoSplitSenseDisposition.OMIT
                    ),
                    (
                        None
                        if option.option_id == selected_option_id
                        else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                    ),
                )
                for option in preview.options
            ),
            preserve_option_id=selected_option_id,
            user_id=123,
            guild_id=456,
            sense_pronunciations=selection.pronunciation_selection_map,
        )

        self.assertEqual((summary.added, summary.updated), (0, 1))
        self.assertEqual(
            (
                factory.client.fields_by_note[100]["ExampleSource"],
                factory.client.fields_by_note[100]["ExampleFlag"],
            ),
            ("corpus", "UNPC"),
        )
        self.assertIn("favorite", factory.client.tags_by_note[100])
        condition = workflow.sync_coordinator.completed_postcondition
        self.assertIsNotNone(condition)
        assert condition is not None
        self.assertEqual(
            {
                target.note_id: target.expected_suspended
                for target in condition.targets
            },
            {100: False},
        )

    def test_auto_split_rebuild_compensates_all_new_siblings_on_preserved_failure(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        state.revision = workflow.repository.note_revision(100)
        active = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        dispositions = (
            AutoSplitSenseDispositionEntry(
                "b0:s1", AutoSplitSenseDisposition.ACTIVE
            ),
            AutoSplitSenseDispositionEntry(
                "b0:s2",
                AutoSplitSenseDisposition.SUSPEND,
                AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
            ),
        )
        factory.client.fail_update_note_fields = True

        with self.assertRaises(AutoSplitCompensatedError) as raised:
            workflow.split.migrate_unsplit_auto_split_selection(
                state,
                preview,
                {"b0:s1": active},
                dispositions=dispositions,
                preserve_option_id="b0:s1",
                user_id=123,
                guild_id=456,
            )

        self.assertNotIn("updateNoteFields failed", str(raised.exception))
        self.assertEqual(set(factory.client.fields_by_note), {100})
        self.assertEqual(factory.client.fields_by_note[100], state.fields)
        self.assertEqual(factory.client.suspended_card_ids, set())
        self.assertIn(("delete_notes", (1000,)), factory.client.calls)
        journal = workflow.split.mutation_journal
        assert isinstance(journal, FakeAutoSplitMutationJournal)
        record = journal.record_by_id("selective-split-test")
        assert record is not None
        self.assertIs(record.phase, AutoSplitMutationPhase.COMMITTED)
        self.assertEqual(record.payload["outcome"], "compensated")
        self.assertNotIn("preserved_fields", record.payload)
        self.assertNotIn("preserved_tags", record.payload)

    def test_auto_split_rebuild_surfaces_recovery_required_when_cleanup_fails(
        self,
    ) -> None:
        base_key = build_base_note_key(
            trad=TERM,
            simp=SECONDARY,
            pos_key="verb",
            pinyin="ren4 tong2",
        )
        factory = FakeAnkiClientFactory(existing_note_keys=(base_key,))
        workflow = _workflow(client_factory=factory, owner_user_id=123)
        preview = _ready_preview(workflow.preview, TERM)
        state = NoteEditState(
            note_id=100,
            note_key=base_key,
            revision="",
            fields={
                "NoteKey": base_key,
                "Traditional": TERM,
                "Simplified": SECONDARY,
                "POS": "Verb",
                "Pinyin": "ren4 tong2",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        factory.client.fields_by_note[100] = dict(state.fields)
        state.revision = workflow.repository.note_revision(100)
        active = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        factory.client.fail_update_note_fields = True
        factory.client.fail_delete_notes = True

        with self.assertRaises(AutoSplitRecoveryRequiredError) as raised:
            workflow.split.migrate_unsplit_auto_split_selection(
                state,
                preview,
                {"b0:s1": active},
                dispositions=(
                    AutoSplitSenseDispositionEntry(
                        "b0:s1", AutoSplitSenseDisposition.ACTIVE
                    ),
                    AutoSplitSenseDispositionEntry(
                        "b0:s2",
                        AutoSplitSenseDisposition.SUSPEND,
                        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
                    ),
                ),
                preserve_option_id="b0:s1",
                user_id=123,
                guild_id=456,
            )

        self.assertIn(1000, factory.client.fields_by_note)
        self.assertEqual(factory.client.sync_full_calls, 1)
        self.assertEqual(workflow.sync_coordinator.complete_calls, 0)
        self.assertEqual(workflow.sync_coordinator.block_calls, 1)
        self.assertEqual(
            raised.exception.mutation.sync.state,
            PostWriteSyncState.BLOCKED,
        )

    def test_preview_view_owner_check_choose_cancel_and_disabled_state(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        context = _context()
        view = _preview_view(object(), context, preview)
        interaction = FakeInteraction(user_id=context.user_id)

        self.assertTrue(_run(view.interaction_check(interaction)))
        intruder = FakeInteraction(user_id=999)
        self.assertFalse(_run(view.interaction_check(intruder)))
        self.assertEqual(intruder.response.messages[0]["content"], "Not your session.")

        _run(_button(view, "Split by meaning").callback(interaction))
        self.assertEqual(
            interaction.response.edits[-1]["content"],
            "Select the meanings to put on separate cards, then Continue to choose examples.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            interaction.response.edits[-1]["embeds"][0].description,
        )
        self.assertIsInstance(
            interaction.response.edits[-1]["view"], SenseSelectionView
        )
        self.assertNotIn(
            "Direct Unsplit Targets",
            {
                field.name
                for field in interaction.response.edits[-1]["embeds"][0].fields
            },
        )

        cancel_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(view, "Cancel").callback(cancel_interaction))
        self.assertEqual(cancel_interaction.response.edits[-1]["content"], "Canceled.")
        self.assertTrue(
            all(getattr(child, "disabled", False) for child in view.children)
        )

        disabled_view = _preview_view(
            object(),
            context,
            _ready_preview(workflow.preview, "patch"),
        )
        self.assertTrue(_button(disabled_view, "Split by meaning").disabled)

    def test_unsplit_add_reports_committed_mutation_with_pending_sync(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        summary = UpsertSummary(
            parsed_terms=[TERM],
            total_candidates=1,
            added=1,
            updated=0,
            rejected=0,
            candidates=[],
            messages=["added term"],
            positioning_results=[],
            mutation=pending_mutation(
                MutationIdentity("unsplit-callback-test"),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            ),
        )
        container = FakeContainer(workflow=workflow, unsplit_result=summary)
        container.presenter = DiscordMessagePresenter()
        view = _preview_view(container, _context(), preview)
        interaction = FakeInteraction()

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.preview.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_confirmed(view).add_unsplit.callback(interaction))

        content = interaction.followup.messages[-1]["content"]
        self.assertIn("Saved locally", content)
        self.assertNotIn("Add failed", content)

    def test_send_preview_creates_one_repository_backed_session(self) -> None:
        workflow = _workflow()
        container = FakeContainer(workflow=workflow)
        context = _context()
        send = AsyncMock()

        with patch.object(
            selective_add_adapter.asyncio,
            "to_thread",
            _immediate_to_thread,
        ):
            handled = _run(
                selective_add_adapter.send_selective_add_preview(
                    send,
                    container=container,
                    context=context,
                    raw_terms=TERM,
                )
            )

        self.assertTrue(handled)
        view = send.await_args.kwargs["view"]
        self.assertIsInstance(view, SelectiveAddPreviewView)
        session = container.sessions.get(view.session_id)
        self.assertEqual(session.user_id, context.user_id)
        self.assertEqual(session.guild_id, context.guild_id)
        self.assertEqual(session.selection.preview.term, TERM)
        self.assertEqual(len(container.session_store), 1)

        send.reset_mock()
        self.assertFalse(
            _run(
                selective_add_adapter.send_selective_add_preview(
                    send,
                    container=container,
                    context=context,
                    raw_terms=f"{TERM}\nsecond",
                )
            )
        )
        send.assert_not_awaited()
        self.assertEqual(len(container.session_store), 1)

        with (
            patch.object(
                selective_add_adapter.asyncio,
                "to_thread",
                _immediate_to_thread,
            ),
            self.assertRaisesRegex(ValueError, "without a Discord user id"),
        ):
            _run(
                selective_add_adapter.send_selective_add_preview(
                    send,
                    container=container,
                    context=DiscordRequestContext(guild_id=456),
                    raw_terms=TERM,
                )
            )
        self.assertEqual(len(container.session_store), 1)

    def test_send_preview_offloads_request_preparation(self) -> None:
        workflow = _workflow()
        container = FakeContainer(workflow=workflow)
        to_thread = AsyncMock(side_effect=_immediate_to_thread)

        with patch.object(selective_add_adapter.asyncio, "to_thread", to_thread):
            handled = _run(
                selective_add_adapter.send_selective_add_preview(
                    AsyncMock(),
                    container=container,
                    context=_context(),
                    raw_terms=TERM,
                )
            )

        self.assertTrue(handled)
        self.assertEqual(to_thread.await_count, 1)
        self.assertIs(
            to_thread.await_args.args[0],
            selective_add_adapter.prepare_selective_add_preview_for_request,
        )

    def test_send_previews_create_one_repository_backed_session_per_term(self) -> None:
        container = FakeContainer(workflow=_workflow())
        send = AsyncMock()
        to_thread = AsyncMock(side_effect=_immediate_to_thread)

        with patch.object(selective_add_adapter.asyncio, "to_thread", to_thread):
            handled = _run(
                selective_add_adapter.send_selective_add_previews(
                    send,
                    container=container,
                    context=_context(),
                    raw_terms=f"{TERM}\nsecond\n{TERM}",
                    max_terms=2,
                )
            )

        self.assertEqual(handled, 2)
        prepared_terms = [
            call.args[3] for call in to_thread.await_args_list
            if call.args[0] is selective_add_adapter.prepare_selective_add_preview_for_request
        ]
        self.assertCountEqual(prepared_terms, [TERM, "second"])
        self.assertEqual(send.await_count, 2)
        self.assertEqual(len(container.session_store), 2)
        sent_views = [call.kwargs["view"] for call in send.await_args_list]
        self.assertCountEqual(
            [view.preview.term for view in sent_views],
            [TERM, "second"],
        )

        rejected_send = AsyncMock()
        rejected_container = FakeContainer(workflow=_workflow())
        with (
            patch.object(
                selective_add_adapter.asyncio,
                "to_thread",
                _immediate_to_thread,
            ),
            self.assertRaisesRegex(ValueError, "max per command is 1"),
        ):
            _run(
                selective_add_adapter.send_selective_add_previews(
                    rejected_send,
                    container=rejected_container,
                    context=_context(),
                    raw_terms=f"{TERM}\nsecond",
                    max_terms=1,
                )
            )
        rejected_send.assert_not_awaited()
        self.assertEqual(len(rejected_container.session_store), 0)

    def test_dictionary_suggestion_requires_owner_confirmation_and_preserves_choice(
        self,
    ) -> None:
        requested = "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86"
        canonical = "\u738b\u516b\u770b\u7da0\u8c46\u2014\u2014\u5c0d\u4e0a\u773c\u4e86"
        language_pack = ConfirmationSelectiveLanguagePack(requested, canonical)
        workflow = _workflow(language_pack=language_pack)
        preparation = workflow.preview.prepare_add_preview(requested)

        self.assertIsInstance(preparation, DictionaryMatchConfirmation)
        payload = dictionary_match_confirmation_payload(preparation)
        self.assertEqual(payload.embeds[0].title, "Confirm Dictionary Match")
        self.assertEqual(
            [(field.name, field.value) for field in payload.embeds[0].fields[:2]],
            [("Requested", requested), ("Suggested", canonical)],
        )
        self.assertEqual(
            language_pack.lookup_policies,
            [DictionaryLookupPolicy.INCLUDE_SUGGESTIONS],
        )

        context = _context()
        suggested_container = FakeContainer(workflow=workflow)
        suggested_view = DictionaryMatchConfirmationView(
            suggested_container,
            context,
            preparation,
        )
        intruder = FakeInteraction(user_id=999)
        self.assertFalse(_run(suggested_view.interaction_check(intruder)))
        self.assertEqual(intruder.response.messages[0]["content"], "Not your session.")

        suggested_interaction = FakeInteraction(user_id=context.user_id)

        async def suggested_after_defer(function, /, *args, **kwargs):
            self.assertEqual(suggested_interaction.response.edits[0]["view"].children[0].label, "Looking up word…")
            return function(*args, **kwargs)

        suggested_to_thread = AsyncMock(side_effect=suggested_after_defer)
        with patch.object(
            asyncio,
            "to_thread",
            suggested_to_thread,
        ):
            _run(
                _button(suggested_view, "Use Suggested Form").callback(
                    suggested_interaction
                )
            )
        suggested_to_thread.assert_awaited_once()
        self.assertIs(
            suggested_to_thread.await_args.args[0],
            selective_add_confirmation.confirm_dictionary_match_for_request,
        )
        suggested_preview_view = suggested_interaction.message.edits[-1]["view"]
        self.assertIsInstance(suggested_preview_view, SelectiveAddPreviewView)
        self.assertEqual(suggested_preview_view.preview.term, canonical)
        self.assertEqual(suggested_preview_view.preview.primary, canonical)
        self.assertEqual(len(suggested_container.session_store), 1)
        self.assertEqual(suggested_interaction.response.edits[0]["view"].children[0].label, "Looking up word…")

        exact_container = FakeContainer(workflow=workflow)
        exact_view = DictionaryMatchConfirmationView(
            exact_container,
            context,
            preparation,
        )
        exact_interaction = FakeInteraction(user_id=context.user_id)

        async def exact_after_defer(function, /, *args, **kwargs):
            self.assertEqual(exact_interaction.response.edits[0]["view"].children[0].label, "Looking up word…")
            return function(*args, **kwargs)

        exact_to_thread = AsyncMock(side_effect=exact_after_defer)
        with patch.object(
            asyncio,
            "to_thread",
            exact_to_thread,
        ):
            _run(_button(exact_view, "Keep Exact Input").callback(exact_interaction))
        exact_to_thread.assert_awaited_once()
        self.assertIs(
            exact_to_thread.await_args.args[0],
            selective_add_confirmation.confirm_dictionary_match_for_request,
        )
        exact_preview_view = exact_interaction.message.edits[-1]["view"]
        self.assertEqual(exact_preview_view.preview.term, requested)
        self.assertEqual(exact_preview_view.preview.primary, requested)
        self.assertEqual(exact_preview_view.preview.entries, ())
        self.assertEqual(len(exact_container.session_store), 1)
        self.assertEqual(exact_interaction.response.edits[0]["view"].children[0].label, "Looking up word…")

        cancel_view = DictionaryMatchConfirmationView(
            FakeContainer(workflow=workflow),
            context,
            preparation,
        )
        cancel_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(cancel_view, "Cancel").callback(cancel_interaction))
        self.assertEqual(cancel_interaction.response.edits[-1]["content"], "Canceled.")
        self.assertTrue(
            all(getattr(child, "disabled", False) for child in cancel_view.children)
        )

    def test_send_preview_routes_dictionary_suggestions_through_confirmation(
        self,
    ) -> None:
        requested = "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86"
        canonical = "\u738b\u516b\u770b\u7da0\u8c46\u2014\u2014\u5c0d\u4e0a\u773c\u4e86"
        workflow = _workflow(
            language_pack=ConfirmationSelectiveLanguagePack(requested, canonical)
        )
        container = FakeContainer(workflow=workflow)
        context = _context()
        send = AsyncMock()

        with patch.object(
            selective_add_adapter.asyncio,
            "to_thread",
            _immediate_to_thread,
        ):
            handled = _run(
                selective_add_adapter.send_selective_add_preview(
                    send,
                    container=container,
                    context=context,
                    raw_terms=requested,
                )
            )

        self.assertTrue(handled)
        self.assertIsInstance(
            send.await_args.kwargs["view"],
            DictionaryMatchConfirmationView,
        )
        self.assertEqual(len(container.session_store), 0)

        confirmation = workflow.preview.prepare_add_preview(requested)
        self.assertIsInstance(confirmation, DictionaryMatchConfirmation)
        with self.assertRaisesRegex(ValueError, "without a Discord user id"):
            DictionaryMatchConfirmationView(
                container,
                DiscordRequestContext(guild_id=456),
                confirmation,
            )

    def test_sense_navigation_and_cancel_update_one_repository_session(self) -> None:
        workflow = _workflow()
        base_preview = _ready_preview(workflow.preview, TERM)
        base_option = base_preview.options[0]
        preview = replace(
            base_preview,
            options=tuple(
                replace(
                    base_option,
                    option_id=f"b0:s{index + 1}",
                    sense_index=index,
                    definition=f"definition {index + 1}",
                    note_key=f"note:{index + 1}",
                )
                for index in range(26)
            ),
        )
        context = _context()
        view = _sense_view(object(), context, preview)

        intruder = FakeInteraction(user_id=999)
        self.assertFalse(_run(view.interaction_check(intruder)))
        self.assertEqual(intruder.response.messages[0]["content"], "Not your session.")

        next_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(view, "Next").callback(next_interaction))
        next_view = next_interaction.response.edits[-1]["view"]
        self.assertIsInstance(next_view, SenseSelectionView)
        self.assertEqual(view.sessions.get(view.session_id).selection.page, 1)
        self.assertEqual(next_view.selection.page, 1)

        previous_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(next_view, "Previous").callback(previous_interaction))
        previous_view = previous_interaction.response.edits[-1]["view"]
        self.assertEqual(previous_view.selection.page, 0)

        cancel_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(previous_view, "Cancel").callback(cancel_interaction))
        self.assertEqual(cancel_interaction.response.edits[-1]["content"], "Canceled.")
        with self.assertRaises(EditSessionNotFound):
            view.sessions.get(view.session_id)

    def test_example_navigation_updates_repository_and_enforces_owner(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        first = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        second = SelectiveExampleCandidate(
            "b0:s2:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        context = _context()
        view = _example_view(
            object(),
            context,
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (first,), "b0:s2": (second,)},
        )

        intruder = FakeInteraction(user_id=999)
        self.assertFalse(_run(view.interaction_check(intruder)))
        self.assertEqual(intruder.response.messages[0]["content"], "Not your session.")

        next_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(view, "Next").callback(next_interaction))
        next_view = next_interaction.response.edits[-1]["view"]
        self.assertEqual(
            view.sessions.get(view.session_id).selection.index,
            1,
        )
        self.assertEqual(next_view.current_option_id, "b0:s2")

        previous_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(next_view, "Previous").callback(previous_interaction))
        previous_view = previous_interaction.response.edits[-1]["view"]
        self.assertEqual(previous_view.current_option_id, "b0:s1")

    def test_missing_definition_preview_uses_explicit_lookup_button(self) -> None:
        workflow = _workflow(language_pack=MissingDefinitionLanguagePack())
        preview = _ready_preview(workflow.preview, "\u721b\u5c3e\u5a03")

        payload = selective_preview_payload(preview)
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)

        self.assertTrue(preview.needs_definition_lookup)
        self.assertIn(
            "No dictionary definition was found", payload.embeds[0].description
        )
        self.assertIsNotNone(_field(payload, "Definition"))
        self.assertTrue(view.add_unsplit.disabled)
        self.assertFalse(view.lookup_definition.disabled)
        self.assertTrue(_button(view, "Split by meaning").disabled)

    def test_lookup_definition_button_enriches_preview_and_allows_add(self) -> None:
        result = _definition_lookup_result()
        workflow = _workflow(
            language_pack=MissingDefinitionLanguagePack(),
            definition_lookup_provider=FakeDefinitionLookupProvider(result),
        )
        preview = _ready_preview(workflow.preview, "\u721b\u5c3e\u5a03")
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        interaction = FakeInteraction(user_id=123)

        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.preview.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(view.lookup_definition.callback(interaction))

        self.assertEqual(
            interaction.response.edits[0]["content"],
            "Looking up definition evidence for \u721b\u5c3e\u5a03.",
        )
        final_view = interaction.message.edits[-1]["view"]
        self.assertIsInstance(final_view, SelectiveAddPreviewView)
        self.assertFalse(final_view.add_unsplit.disabled)
        self.assertIn(
            "A slang term", next(field.value for field in interaction.message.edits[-1]["embeds"][0].fields if field.name == "Definition")
        )

    def test_add_card_after_definition_lookup_writes_enriched_card_without_review_tag(
        self,
    ) -> None:
        result = _definition_lookup_result()
        workflow = _workflow(
            language_pack=MissingDefinitionLanguagePack(),
            definition_lookup_provider=FakeDefinitionLookupProvider(result),
        )
        preview = workflow.preview.lookup_definition(
            _ready_preview(workflow.preview, "\u721b\u5c3e\u5a03"),
            bundle_pronunciations={},
        )

        summary = workflow.split.upsert_definition_lookup(
            preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(summary.added, 1)
        candidate = summary.candidates[0]
        self.assertEqual(candidate.fields["DefinitionSource"], "llm_synthesis:zhwiki")
        self.assertEqual(candidate.fields["DefinitionFlag"], "LLM-generated")
        self.assertEqual(candidate.fields["ExampleSource"], "corpus")
        self.assertEqual(candidate.fields["ExampleFlag"], "zhwiki")
        self.assertNotIn("review-needed", candidate.tags)

    def test_custom_definition_modal_enriches_missing_preview_and_adds_custom_card(
        self,
    ) -> None:
        workflow = _workflow(language_pack=MissingDefinitionLanguagePack())
        preview = _ready_preview(workflow.preview, MISSING_TERM)
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        modal_interaction = FakeInteraction(user_id=123)

        _run(view.custom_definition.callback(modal_interaction))

        modal = modal_interaction.response.modal
        self.assertIsInstance(modal, SelectivePreviewDefinitionModal)
        self.assertEqual(modal.source_input.default, "custom")
        self.assertIsNotNone(modal.pos_input)

        modal.definition_input._value = (
            "A user supplied definition for this slang term."
        )
        modal.source_input._value = ""
        modal.pos_input._value = ""
        submit_interaction = FakeInteraction(user_id=123)

        async def apply_after_loading_edit(function, /, *args, **kwargs):
            self.assertEqual(len(submit_interaction.response.edits), 1)
            return function(*args, **kwargs)

        with patch(
            "tests.helpers.selective_add_views.asyncio.to_thread",
            apply_after_loading_edit,
        ):
            _run(modal.on_submit(submit_interaction))

        self.assertEqual(submit_interaction.response.deferred, [])
        self.assertEqual(len(submit_interaction.response.edits), 1)
        enriched_view = submit_interaction.message.edits[-1]["view"]
        self.assertIsInstance(enriched_view, SelectiveAddPreviewView)
        self.assertFalse(enriched_view.add_unsplit.disabled)
        self.assertEqual(enriched_view.preview.definition_override.source, "custom")
        self.assertEqual(enriched_view.preview.definition_override.part_of_speech, "")

        summary = workflow.split.upsert_definition_override(
            enriched_view.preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )
        candidate = summary.candidates[0]
        self.assertEqual(candidate.fields["POS"], "unspecified")
        self.assertIn("A user supplied definition", candidate.fields["Definition"])
        self.assertEqual(candidate.fields["DefinitionSource"], "custom")
        self.assertEqual(candidate.fields["DefinitionFlag"], "")

    def test_custom_definition_button_prefills_lookup_definition_as_custom_source(
        self,
    ) -> None:
        workflow = _workflow(
            language_pack=MissingDefinitionLanguagePack(),
            definition_lookup_provider=FakeDefinitionLookupProvider(
                _definition_lookup_result()
            ),
        )
        preview = workflow.preview.lookup_definition(
            _ready_preview(workflow.preview, MISSING_TERM),
            bundle_pronunciations={},
        )
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        interaction = FakeInteraction(user_id=123)

        _run(view.custom_definition.callback(interaction))

        modal = interaction.response.modal
        self.assertIsInstance(modal, SelectivePreviewDefinitionModal)
        self.assertIn("A slang term", modal.definition_input.default)
        self.assertEqual(modal.source_input.default, "custom")
        self.assertEqual(modal.pos_input.default, "Noun")

    def test_custom_definition_button_prefills_dictionary_definitions_for_unsplit_preview(
        self,
    ) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        interaction = FakeInteraction(user_id=123)

        _run(view.custom_definition.callback(interaction))

        modal = interaction.response.modal
        self.assertIsInstance(modal, SelectivePreviewDefinitionModal)
        self.assertEqual(
            modal.definition_input.default,
            "1. to approve or agree with\n2. to identify with",
        )
        self.assertIn("to approve or agree with", modal.definition_input.default)
        self.assertIn("to identify with", modal.definition_input.default)
        self.assertEqual(modal.source_input.default, "custom")
        self.assertEqual(modal.bundle_index, 0)
        self.assertEqual(modal.locked_part_of_speech, "Verb")
        self.assertIsNone(modal.pos_input)

    def test_numbered_custom_definition_draft_saves_as_separate_definitions(
        self,
    ) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        modal_interaction = FakeInteraction(user_id=123)
        _run(view.custom_definition.callback(modal_interaction))
        modal = modal_interaction.response.modal

        modal.definition_input._value = modal.definition_input.default
        modal.source_input._value = ""
        self.assertEqual(modal.locked_part_of_speech, "Verb")
        self.assertIsNone(modal.pos_input)
        submit_interaction = FakeInteraction(user_id=123)
        with patch(
            "tests.helpers.selective_add_views.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(modal.on_submit(submit_interaction))

        self.assertEqual(submit_interaction.response.deferred, [])
        self.assertEqual(len(submit_interaction.response.edits), 1)
        enriched_view = submit_interaction.message.edits[-1]["view"]
        self.assertFalse(_button(enriched_view, "Split by meaning").disabled)
        self.assertEqual(
            [option.option_id for option in enriched_view.preview.options],
            ["b0:custom:s1", "b0:custom:s2"],
        )
        self.assertEqual(
            [option.definition for option in enriched_view.preview.options],
            ["to approve or agree with", "to identify with"],
        )
        self.assertIn(
            "Verb card · 2 senses · Custom",
            {
                field.name
                for field in submit_interaction.message.edits[-1]["embeds"][
                    0
                ].fields
            },
        )
        summary = workflow.unsplit.upsert_unsplit(
            enriched_view.preview,
            bundle_pronunciations={},
            user_id=123,
            guild_id=456,
        )

        self.assertEqual(
            summary.candidates[0].fields["Definition"],
            "1. to approve or agree with<br>2. to identify with",
        )
        self.assertEqual(summary.candidates[0].fields["DefinitionSource"], "custom")

    def test_custom_definition_prefers_visible_senses_over_cedict_seed(self) -> None:
        workflow = _workflow(language_pack=ConflictingSeedLanguagePack())
        preview = _ready_preview(workflow.preview, TERM)
        view = _preview_view(FakeContainer(workflow=workflow), _context(), preview)
        interaction = FakeInteraction(user_id=123)

        _run(view.custom_definition.callback(interaction))

        modal = interaction.response.modal
        self.assertIsInstance(modal, SelectivePreviewDefinitionModal)
        self.assertIn("to approve or agree with", modal.definition_input.default)
        self.assertIn("to identify with", modal.definition_input.default)
        self.assertNotIn("conflicting cedict seed", modal.definition_input.default)

    def test_sense_selection_menu_navigation_and_continue_success(self) -> None:
        workflow = _workflow(
            corpus_provider=FakeCorpusProvider(
                (
                    CorpusExampleCandidate(
                        text=EXAMPLE_TEXT,
                        translation="",
                        source="General",
                        source_id="general",
                        lookup_term=TERM,
                        example_source="corpus",
                        example_flag="BWB",
                        source_type="sqlite_index",
                        latency_class="sync",
                        requires_review_before_auto_apply=False,
                    ),
                )
            )
        )
        preview = _ready_preview(workflow.preview, TERM)
        container = FakeContainer(workflow=workflow)
        context = _context()
        view = _sense_view(container, context, preview)
        interaction = FakeInteraction(user_id=context.user_id)
        menu = _select(view, SenseSelectionMenu)
        menu._values = ["b0:s1"]

        self.assertFalse(hasattr(menu, "parent_view"))
        _run(menu.callback(interaction))

        refreshed = interaction.response.edits[-1]["view"]
        self.assertIsInstance(refreshed, SenseSelectionView)
        self.assertEqual(
            interaction.response.edits[-1]["content"],
            "Selected 1 sense(s). Continue to choose examples.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            interaction.response.edits[-1]["embeds"][0].description,
        )
        self.assertFalse(_button(refreshed, "Continue").disabled)

        continue_interaction = FakeInteraction(user_id=context.user_id)
        with patch(
            "asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_button(refreshed, "Continue").callback(continue_interaction))

        self.assertEqual(
            continue_interaction.response.edits[0]["content"],
            "Looking up examples for 1 selected sense.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            continue_interaction.response.edits[0]["embeds"][0].description,
        )
        self.assertEqual(
            continue_interaction.message.edits[-1]["content"],
            "Choose one example for this sense.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            continue_interaction.message.edits[-1]["embeds"][0].description,
        )
        self.assertIsInstance(
            continue_interaction.message.edits[-1]["view"], ExampleSelectionView
        )

    def test_sense_selection_continue_restores_view_on_lookup_failure(self) -> None:
        workflow = _workflow(
            corpus_provider=FailingCorpusProvider(RuntimeError("index unavailable"))
        )
        preview = _ready_preview(workflow.preview, TERM)
        view = _sense_view(
            FakeContainer(workflow=workflow),
            _context(),
            preview,
            selected_ids=("b0:s1",),
        )
        interaction = FakeInteraction(user_id=123)

        with patch(
            "asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_button(view, "Continue").callback(interaction))

        self.assertEqual(
            interaction.message.edits[-1]["content"],
            "Examples could not be loaded. Please try Continue again.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            interaction.message.edits[-1]["embeds"][0].description,
        )
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            SenseSelectionView,
        )

    def test_initial_delivery_uses_advanced_primary_action_and_keeps_beginner_unsplit(self):
        from anki_builder_app.interfaces.discord.workflows.selective_add.preparation import send_selective_add_preparation
        workflow = _workflow()
        exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(True, frozenset(), "http://ollama", Path("/hanlp"), exposure_mode=AutoSplitExposureMode.ALL_AUTHORIZED),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )
        container = FakeContainer(workflow=workflow, exposure=exposure)
        for difficulty in ("advanced", "beginner"):
            with self.subTest(difficulty=difficulty):
                preview = replace(_ready_preview(workflow.preview, TERM), profile_id=_context().profile_id, language_pack_id="chinese", example_difficulty=difficulty)
                send = AsyncMock(return_value=None)
                view = _run(send_selective_add_preparation(send, container=container, context=_context(), preparation=preview, automatic_card_status=False))
                delivered = send.call_args.kwargs
                self.assertIs(delivered["view"], view)
                self.assertEqual("Auto-Split" in _buttons_by_label(view), difficulty == "advanced")
                self.assertEqual("Auto-Split suggests" in delivered["embeds"][0].description, difficulty == "advanced")
                self.assertIn("Keep as one card", _buttons_by_label(view))
                view.stop()

    def test_auto_select_split_uses_reviewed_examples_without_corpus_refetch(
        self,
    ) -> None:
        workflow = _workflow()
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
            card_template_id="template",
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
        container = FakeContainer(workflow=workflow, exposure=exposure)
        view = _preview_view(container, _context(), preview)
        option_ids = (preview.options[0].option_id,)
        candidates = {
            option_id: SelectiveExampleCandidate(
                f"{option_id}:auto",
                f"reviewed {index}",
                "",
                "UNPC",
                "auto-split",
                "corpus",
                "UNPC",
            )
            for index, option_id in enumerate(option_ids, 1)
        }
        selection = SelectiveSenseSelection(
            preview,
            selected_option_ids=option_ids,
            example_groups=tuple(
                (option_id, (candidate,)) for option_id, candidate in candidates.items()
            ),
            chosen_examples=tuple(candidates.items()),
            pronunciation_selections=tuple(
                (
                    option_id,
                    preview.option_by_id(option_id).pronunciation,
                )
                for option_id in option_ids
            ),
        )
        result = AutoSplitReviewResult(
            AutoSplitProposalStatus.READY,
            selection,
            tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    (
                        AutoSplitSenseDisposition.ACTIVE
                        if option.option_id in option_ids
                        else AutoSplitSenseDisposition.NEEDS_REVIEW
                    ),
                    (
                        None
                        if option.option_id in option_ids
                        else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                    ),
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
                len(option_ids),
                len(preview.options) - len(option_ids),
            ),
        )
        interaction = FakeInteraction(user_id=123)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.AutoSplitReviewCallbackGateway.propose",
                return_value=result,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            _run(_button(view, "Auto-Split").callback(interaction))

        current = view.sessions.get(view.session_id)
        self.assertIsNotNone(current.auto_split_review)
        self.assertEqual(current.selection.selected_examples, candidates)
        review_view = interaction.message.edits[-1]["view"]
        self.assertIsInstance(review_view, SelectiveAutoSplitDispositionReviewView)
        unresolved_count = len(preview.options) - len(option_ids)
        unresolved_label = "Sense" if unresolved_count == 1 else "Senses"
        self.assertTrue(
            _button(
                review_view,
                f"Resolve {unresolved_count} {unresolved_label} First",
            ).disabled
        )

    def test_auto_select_split_zero_matches_enters_unresolved_review(self) -> None:
        workflow = _workflow()
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
            card_template_id="template",
        )
        exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(
                True,
                frozenset({123}),
                "http://ollama",
                Path("/hanlp"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            ),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )
        container = FakeContainer(workflow=workflow, exposure=exposure)
        view = _preview_view(container, _context(), preview)
        result = AutoSplitReviewResult(
            AutoSplitProposalStatus.ABSTAINED,
            SelectiveSenseSelection(preview),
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
        interaction = FakeInteraction(user_id=123)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.AutoSplitReviewCallbackGateway.propose",
                return_value=result,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            _run(_button(view, "Auto-Split").callback(interaction))

        current = view.sessions.get(view.session_id)
        assert current.auto_split_review is not None
        self.assertEqual(current.selection.selected_option_ids, ())
        self.assertTrue(
            all(
                entry.disposition is AutoSplitSenseDisposition.NEEDS_REVIEW
                for entry in current.auto_split_review.dispositions
            )
        )
        review_view = interaction.message.edits[-1]["view"]
        self.assertIsInstance(
            review_view,
            SelectiveAutoSplitDispositionReviewView,
        )
        unresolved_count = len(preview.options)
        unresolved_label = "Sense" if unresolved_count == 1 else "Senses"
        self.assertTrue(
            _button(
                review_view,
                f"Resolve {unresolved_count} {unresolved_label} First",
            ).disabled
        )
        self.assertEqual(interaction.followup.messages, [])

        manual_interaction = FakeInteraction(user_id=123)
        _run(
            _button(
                review_view,
                "Discard & Choose Manually",
            ).callback(manual_interaction)
        )

        self.assertIsNone(view.sessions.get(view.session_id).auto_split_review)
        self.assertIsInstance(
            manual_interaction.response.edits[-1]["view"],
            SenseSelectionView,
        )

    def test_auto_select_split_operational_failure_restores_initial_preview(self) -> None:
        workflow = _workflow()
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
            card_template_id="template",
        )
        exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(
                True,
                frozenset({123}),
                "http://ollama",
                Path("/hanlp"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            ),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )
        view = _preview_view(
            FakeContainer(workflow=workflow, exposure=exposure),
            _context(),
            preview,
        )
        result = AutoSplitReviewResult(
            AutoSplitProposalStatus.FAILED,
            None,
            (),
            AutoSplitReviewProvenance(
                "policy",
                "model",
                "digest",
                "analyzer",
                "artifact",
                "corpus",
                0,
                len(preview.options),
                (AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE.value,),
            ),
        )
        interaction = FakeInteraction(user_id=123)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.AutoSplitReviewCallbackGateway.propose",
                return_value=result,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.asyncio.to_thread",
                _immediate_to_thread,
            ),
        ):
            _run(_button(view, "Auto-Split").callback(interaction))

        self.assertIsNone(view.sessions.get(view.session_id).auto_split_review)
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            SelectiveAddPreviewView,
        )
        self.assertIn(
            "temporarily unavailable",
            interaction.followup.messages[-1]["content"],
        )

    def test_auto_select_split_button_accepts_cross_pos_multi_sense_preview(
        self,
    ) -> None:
        workflow = _workflow()
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
            card_template_id="template",
        )
        first, second = preview.options[:2]
        singleton_only = replace(
            preview,
            options=(
                replace(
                    first,
                    pos_key="noun",
                    pos_label="noun",
                    base_note_key="noun:base",
                    note_key="noun:base",
                ),
                replace(
                    second,
                    pos_key="verb",
                    pos_label="verb",
                    base_note_key="verb:base",
                    note_key="verb:base",
                ),
            ),
        )
        true_split = replace(
            preview,
            options=(
                replace(
                    first,
                    pos_key="noun",
                    pos_label="noun",
                    base_note_key="noun:base",
                    note_key="noun:base:s1",
                ),
                replace(
                    second,
                    pos_key="noun",
                    pos_label="noun",
                    base_note_key="noun:base",
                    note_key="noun:base:s2",
                ),
            ),
        )
        exposure = AutoSplitExposurePolicy(
            SenseAutoSplitConfig(
                True,
                frozenset({123}),
                "http://ollama",
                Path("/hanlp"),
                exposure_mode=AutoSplitExposureMode.ALLOWLIST,
            ),
            replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, attested=True),
        )
        container = FakeContainer(workflow=workflow, exposure=exposure)

        cross_pos_view = _preview_view(container, _context(), singleton_only)
        visible_view = _preview_view(container, _context(), true_split)

        self.assertIn("Auto-Split", _buttons_by_label(cross_pos_view))
        self.assertIn("Auto-Split", _buttons_by_label(visible_view))

    def test_auto_select_split_timeout_restores_initial_preview(self) -> None:
        workflow = _workflow()
        preview = replace(
            _ready_preview(workflow.preview, TERM),
            language_pack_id="chinese",
            card_template_id="template",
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
        view = _preview_view(
            FakeContainer(workflow=workflow, exposure=exposure),
            _context(),
            preview,
        )
        interaction = FakeInteraction(user_id=123)

        with (
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.AUTO_SPLIT_UI_TIMEOUT_SECONDS",
                0.0,
            ),
            patch(
                "anki_builder_app.interfaces.discord.workflows.selective_add.auto_split_start.asyncio.to_thread",
                _pending_to_thread,
            ),
        ):
            _run(_button(view, "Auto-Split").callback(interaction))

        current = view.sessions.get(view.session_id)
        self.assertIsNone(current.auto_split_review)
        self.assertEqual(current.selection.selected_option_ids, ())
        self.assertIsInstance(
            interaction.message.edits[-1]["view"],
            SelectiveAddPreviewView,
        )
        self.assertEqual(
            interaction.followup.messages[-1]["content"],
            "Automatic split review is temporarily unavailable.",
        )

    def test_example_menu_selects_current_example_and_advances(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        first = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        second = SelectiveExampleCandidate(
            "b0:s2:c0",
            "\u4ed6\u5f88\u8a8d\u540c\u9019\u7a2e\u8eab\u5206\u3002",
            "",
            "General",
            "general",
            "corpus",
            "BWB",
        )
        view = _example_view(
            object(),
            _context(),
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (first,), "b0:s2": (second,)},
        )
        interaction = FakeInteraction(user_id=123)
        menu = _select(view, ExampleSelectionMenu)
        menu._values = ["b0:s1:c0"]

        self.assertFalse(hasattr(menu, "parent_view"))
        _run(menu.callback(interaction))

        self.assertEqual(view.selection.selected_examples["b0:s1"], first)
        self.assertEqual(view.selection.index, 1)
        self.assertEqual(
            interaction.response.edits[-1]["content"],
            "Choose one example for this sense.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            interaction.response.edits[-1]["embeds"][0].description,
        )

    def test_example_view_skip_custom_modal_llm_and_finalize_paths(self) -> None:
        workflow = _workflow(
            sense_fallback_provider=FakeSenseFallbackProvider(
                generation=ExampleGenerationResult(
                    status="ok",
                    candidates=(
                        LlmGeneratedExampleCandidate(
                            zh="\u6211\u8a8d\u540c\u4ed6\u7684\u6c7a\u5b9a\u3002"
                        ),
                    ),
                ),
                judgement=ExampleJudgementResult(
                    status="ok",
                    row_decision="llm_review_candidate",
                    candidates=(
                        LlmJudgedExampleCandidate(
                            zh="\u6211\u8a8d\u540c\u4ed6\u7684\u6c7a\u5b9a\u3002",
                            decision="review_candidate",
                            sense_match_score=0.95,
                            pos_match_score=0.9,
                            naturalness_score=0.9,
                            study_value_score=0.8,
                            ambiguity_score=0.1,
                        ),
                    ),
                ),
            )
        )
        preview = _ready_preview(workflow.preview, TERM)
        context = _context()
        selected_example = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )
        view = _example_view(
            FakeContainer(workflow=workflow),
            context,
            preview,
            ("b0:s1", "b0:s2"),
            {"b0:s1": (selected_example,), "b0:s2": ()},
            selected_examples={"b0:s1": selected_example},
            index=1,
        )

        modal_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(view, "Custom Example").callback(modal_interaction))
        self.assertIsInstance(
            modal_interaction.response.modal,
            SelectiveCustomExampleModal,
        )

        empty_modal = SelectiveCustomExampleModal(
            view.session_id,
            sessions=view.sessions,
            container=view.container,
            context=view.context,
        )
        empty_modal.sentence_input._value = "  "
        _run(empty_modal.on_submit(FakeInteraction(user_id=context.user_id)))

        custom_modal = SelectiveCustomExampleModal(
            view.session_id,
            sessions=view.sessions,
            container=view.container,
            context=view.context,
        )
        custom_modal.sentence_input._value = (
            "\u6211\u8a8d\u540c\u4ed6\u7684\u6c7a\u5b9a\u3002"
        )
        custom_modal.source_input._value = "manual"
        custom_interaction = FakeInteraction(user_id=context.user_id)
        _run(custom_modal.on_submit(custom_interaction))
        self.assertEqual(
            view.selection.selected_examples["b0:s2"].example_source,
            "manual",
        )
        self.assertEqual(
            custom_interaction.response.edits[-1]["content"],
            "Choose one example for this sense.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            custom_interaction.response.edits[-1]["embeds"][0].description,
        )

        definition_modal_interaction = FakeInteraction(user_id=context.user_id)
        _run(view.custom_definition.callback(definition_modal_interaction))
        definition_modal = definition_modal_interaction.response.modal
        self.assertIsInstance(definition_modal, SelectiveSenseDefinitionModal)
        self.assertEqual(definition_modal.source_input.default, "custom")

        definition_modal.definition_input._value = (
            "manual definition for this split option"
        )
        definition_modal.source_input._value = ""
        definition_interaction = FakeInteraction(user_id=context.user_id)
        _run(definition_modal.on_submit(definition_interaction))

        refreshed = definition_interaction.response.edits[-1]["view"]
        self.assertIsInstance(refreshed, ExampleSelectionView)
        self.assertEqual(
            refreshed.selection.definition_override_map["b0:s2"].definition,
            "manual definition for this split option",
        )
        self.assertEqual(
            refreshed.selection.definition_override_map["b0:s2"].source,
            "custom",
        )

        finalize_container = FakeContainer(
            workflow=workflow,
            split_result=UpsertSummary(
                parsed_terms=[TERM],
                total_candidates=1,
                added=1,
                updated=0,
                rejected=0,
                candidates=[],
                messages=["added term"],
                positioning_results=[],
                mutation=pending_mutation(
                    MutationIdentity("selective-callback-test"),
                    pre_sync=PreWriteSyncOutcome(
                        PreWriteSyncState.SYNCHRONIZED
                    ),
                ),
            ),
        )
        finalize_container.presenter = DiscordMessagePresenter()
        finalized = _example_view(
            finalize_container,
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": (selected_example,)},
            selected_examples={"b0:s1": selected_example},
        )
        auto_split_source = finalized.sessions.get(finalized.session_id)
        finalized.sessions.apply_auto_split_if_current(
            finalized.session_id,
            auto_split_source.selection_revision,
            auto_split_source.auto_split_review_revision,
            finalized.selection,
            AutoSplitReviewProvenance(
                "policy",
                "model",
                "digest",
                "analyzer",
                "artifact",
                "corpus",
                1,
                len(preview.options) - 1,
            ),
            tuple(
                AutoSplitSenseDispositionEntry(
                    option.option_id,
                    (
                        AutoSplitSenseDisposition.ACTIVE
                        if option.option_id == "b0:s1"
                        else AutoSplitSenseDisposition.OMIT
                    ),
                    (
                        None
                        if option.option_id == "b0:s1"
                        else AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                    ),
                )
                for option in preview.options
            ),
        )
        finalize_interaction = FakeInteraction(user_id=context.user_id)
        _run(partial(finalized.save_selection, button=finalized.finalize)(finalize_interaction))

        self.assertIn(
            "current Auto-Split review",
            finalize_interaction.response.messages[-1]["content"],
        )
        self.assertEqual(finalize_interaction.response.edits, [])
        self.assertEqual(finalize_interaction.followup.messages, [])

        llm_view = _example_view(
            FakeContainer(workflow=workflow),
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": ()},
        )
        llm_interaction = FakeInteraction(user_id=context.user_id)
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_button(llm_view, "Generate examples").callback(llm_interaction))
        self.assertEqual(
            llm_interaction.response.edits[0]["content"],
            "Generating examples… You can choose a sentence when they are ready.",
        )
        self.assertIn(
            "Pinyin: `ren4 tong2`",
            llm_interaction.response.edits[0]["embeds"][0].description,
        )
        self.assertEqual(
            llm_interaction.message.edits[-1]["content"],
            "Choose one example for this sense.",
        )

        skipped = _example_view(
            object(),
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": ()},
        )
        skip_interaction = FakeInteraction(user_id=context.user_id)
        _run(_button(skipped, "Skip This Sense").callback(skip_interaction))
        self.assertEqual(
            skip_interaction.response.edits[-1]["content"], "No senses selected."
        )

    def test_finalize_and_llm_failure_paths_restore_current_message(self) -> None:
        workflow = _workflow()
        preview = _ready_preview(workflow.preview, TERM)
        context = _context()
        example = SelectiveExampleCandidate(
            "b0:s1:c0", EXAMPLE_TEXT, "", "General", "general", "corpus", "BWB"
        )

        failing_finalize = _example_view(
            FakeContainer(workflow=workflow, split_error=RuntimeError("anki down")),
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": (example,)},
            selected_examples={"b0:s1": example},
        )
        finalize_interaction = FakeInteraction(user_id=context.user_id)
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(
                partial(failing_finalize.save_selection, button=failing_finalize.finalize)(
                    finalize_interaction
                )
            )
        self.assertEqual(
            finalize_interaction.followup.messages[-1]["content"],
            "Add split cards failed: The card operation could not finish. "
            "Review the current result before retrying.",
        )
        self.assertEqual(
            finalize_interaction.message.edits[-1]["content"],
            "Choose one example for this sense.",
        )

        failing_llm = _example_view(
            FakeContainer(workflow=workflow, llm_error=RuntimeError("ollama down")),
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": ()},
        )
        llm_interaction = FakeInteraction(user_id=context.user_id)
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_button(failing_llm, "Generate examples").callback(llm_interaction))
        self.assertEqual(
            llm_interaction.followup.messages[-1]["content"],
            "Examples could not be generated. Try again or write a sentence.",
        )

        empty_llm = _example_view(
            FakeContainer(workflow=workflow),
            context,
            preview,
            ("b0:s1",),
            {"b0:s1": ()},
        )
        empty_interaction = FakeInteraction(user_id=context.user_id)
        with patch(
            "anki_builder_app.interfaces.discord.workflows.selective_add.examples.asyncio.to_thread",
            _immediate_to_thread,
        ):
            _run(_button(empty_llm, "Generate examples").callback(empty_interaction))
        self.assertEqual(
            empty_interaction.followup.messages[-1]["content"],
            "No examples were generated. Choose another source or write a sentence.",
        )


def _selection_with_human_reviewed_auto_split_fallback(
    preview: SelectiveAddPreview,
) -> SelectiveSenseSelection:
    option = preview.options[0]
    example = SelectiveExampleCandidate(
        option_id=f"{option.option_id}:auto-review:unpc:0",
        text=EXAMPLE_TEXT,
        translation="An example selected by the reviewer.",
        source_label="UNPC",
        source_filter=AUTO_SPLIT_EXAMPLE_SOURCE_FILTER,
        example_source="corpus",
        example_flag="UNPC",
    )
    review_candidate = AutoSplitReviewCandidateOption(
        option_id=option.option_id,
        example=example,
        reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
    )
    return selection_with_auto_split_review_candidate(
        SelectiveSenseSelection(preview),
        review_candidate,
        (review_candidate,),
    )



def _buttons_by_label(view) -> dict[str, object]:
    return {
        child.label: child for child in view.children if getattr(child, "label", None)
    }


def _preview_view(container, context, preview) -> SelectiveAddPreviewView:
    sessions, session_id = _store_selection(context, SelectiveSenseSelection(preview))
    return SelectiveAddPreviewView(
        session_id,
        sessions=sessions,
        container=_auto_split_container(container),
        context=context,
    )


def _sense_view(
    container,
    context,
    preview,
    *,
    page: int = 0,
    selected_ids: tuple[str, ...] = (),
) -> SenseSelectionView:
    selection = SelectiveSenseSelection(
        preview,
        page=page,
        selected_option_ids=selected_ids,
    )
    sessions, session_id = _store_selection(context, selection)
    view_container = _auto_split_container(container)
    return SenseSelectionView(
        session_id,
        sessions=sessions,
        container=view_container,
        context=context,
        preview_view_factory=lambda: SelectiveAddPreviewView(
            session_id,
            sessions=sessions,
            container=view_container,
            context=context,
        ),
    )


def _example_view(
    container,
    context,
    preview,
    selected_option_ids,
    examples_by_option,
    *,
    selected_examples=None,
    definition_overrides=None,
    pronunciation_selections=None,
    index: int = 0,
    preserve_option_id: str = "",
) -> ExampleSelectionView:
    selected_pronunciations = pronunciation_selections or {
        option_id: preview.option_by_id(option_id).pronunciation
        for option_id in selected_option_ids
    }
    selection = SelectiveSenseSelection(
        preview,
        selected_option_ids=tuple(selected_option_ids),
        example_groups=tuple(examples_by_option.items()),
        chosen_examples=tuple((selected_examples or {}).items()),
        definition_overrides=tuple((definition_overrides or {}).items()),
        pronunciation_selections=tuple(selected_pronunciations.items()),
        index=index,
        preserve_option_id=preserve_option_id,
    )
    sessions, session_id = _store_selection(context, selection)
    return ExampleSelectionView(
        session_id,
        sessions=sessions,
        container=_auto_split_container(container),
        context=context,
    )


def _store_selection(context, selection):
    sessions = build_edit_session_services().selective_add
    user_id = getattr(context, "user_id", None) or 123
    guild_id = getattr(context, "guild_id", None)
    profile_id = getattr(context, "profile_id", None) or "profile-selective"
    selection = selection.with_preview(replace(
        selection.preview,
        profile_id=selection.preview.profile_id or profile_id,
        anki_account_binding=selection.preview.anki_account_binding or "test-account-binding",
    ))
    session_id = sessions.create(
        selection,
        user_id=user_id,
        guild_id=guild_id,
    )
    return sessions, session_id


def _field(payload, name):
    return next(field for field in payload.embeds[0].fields if field.name == name)


def _button(view, label: str):
    return _buttons_by_label(view)[label]


def _select(view, select_type):
    for child in view.children:
        if isinstance(child, select_type):
            return child
    raise AssertionError(f"missing select {select_type}")


def _run(awaitable):
    return asyncio.run(awaitable)


async def _immediate_to_thread(function, /, *args, **kwargs):
    return function(*args, **kwargs)


async def _pending_to_thread(function, /, *args, **kwargs):
    del function, args, kwargs
    await asyncio.Future()


def _example_result():
    return SimpleNamespace(
        text="\u4ed6\u5b8c\u5168\u8a8d\u540c\u9019\u500b\u6c7a\u5b9a\u3002",
        translation="He fully agreed with this decision.",
        source="Tatoeba",
        flag="Tatoeba",
    )


class ConfirmationSelectiveLanguagePack(SelectiveLanguagePack):
    """Language-pack fake exposing one unique heuristic suggestion."""

    def __init__(self, requested: str, canonical: str) -> None:
        self.requested = requested
        self.canonical = canonical
        self.lookup_policies: list[DictionaryLookupPolicy] = []

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        self.lookup_policies.append(policy)
        if (
            term == self.requested
            and policy is DictionaryLookupPolicy.INCLUDE_SUGGESTIONS
        ):
            return DictionaryLookupResult(
                requested_term=term,
                suggestion=DictionarySuggestion(
                    self.canonical,
                    ({"traditional": self.canonical},),
                    "xiehouyu-separator",
                ),
            )
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(
                term,
                ({"traditional": term},),
                "exact",
            ),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        return DictionaryForms(matched_term or term, "")

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        return []


class SenseAwareSelectiveLanguagePack(SelectiveLanguagePack):
    """Language pack fake with sense-associated readings across two bundles."""

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(
                term,
                ({"traditional": DAFU, "simplified": DAFU},),
                "exact",
            ),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        return DictionaryForms(DAFU, DAFU)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(definitions=(), pronunciation=DAFU_DOCTOR_PINYIN)

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        doctor = mandarin_pronunciation_option(DAFU_DOCTOR_PINYIN)
        official = mandarin_pronunciation_option(DAFU_OFFICIAL_PINYIN)
        return [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("(medical) doctor", "historical official"),
                example_text="",
                pronunciation=DAFU_DOCTOR_PINYIN,
                source_url="https://example.invalid/dict",
                senses=(
                    DictionarySenseData("(medical) doctor", (doctor,)),
                    DictionarySenseData("historical official", (official,)),
                ),
                pronunciation_options=(doctor, official),
            ),
            DictionaryBundle(
                part_of_speech_key="name",
                part_of_speech_label="Name",
                definitions=("a surname",),
                example_text="",
                pronunciation=DAFU_OFFICIAL_PINYIN,
                source_url="https://example.invalid/dict",
                senses=(DictionarySenseData("a surname", (official,)),),
                pronunciation_options=(official,),
            ),
        ]

    def secondary_form(self, term: str) -> str:
        return DAFU

    def example_lookup_terms(
        self,
        primary: str,
        secondary: str,
        term: str,
    ) -> list[str]:
        return [DAFU]


class ConflictingSeedLanguagePack(SelectiveLanguagePack):
    """Language pack fake whose CEDICT seed disagrees with visible Kaikki senses."""

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=("conflicting cedict seed gloss",),
            pronunciation="ren4 tong2",
            part_of_speech_label=part_of_speech_label,
        )


class SameFormSelectiveLanguagePack(SelectiveLanguagePack):
    """Language pack fake for same traditional/simplified form entries."""

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(
                term,
                ({"traditional": SAME_FORM_TERM, "simplified": SAME_FORM_TERM},),
                "exact",
            ),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        return DictionaryForms(SAME_FORM_TERM, SAME_FORM_TERM)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(),
            pronunciation=SAME_FORM_PINYIN,
            part_of_speech_label=part_of_speech_label,
        )

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        return [
            DictionaryBundle(
                part_of_speech_key="adj",
                part_of_speech_label="Adjective",
                definitions=("urinary",),
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="https://example.invalid/dict",
                entries=(),
            ),
            DictionaryBundle(
                part_of_speech_key="verb",
                part_of_speech_label="Verb",
                definitions=("to urinate",),
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="https://example.invalid/dict",
                entries=(),
            ),
        ]

    def secondary_form(self, term: str) -> str:
        return SAME_FORM_TERM

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [primary]


class FailingCorpusProvider(FakeCorpusProvider):
    """Corpus lookup fake that raises."""

    def __init__(self, error: Exception) -> None:
        super().__init__(())
        self.error = error

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        self.calls.append(query)
        raise self.error


class _AutoSplitContainer:
    def __init__(self, wrapped) -> None:
        self.wrapped = wrapped

    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        if dependency is AutoSplitExposurePolicy:
            return _disabled_auto_split_exposure()
        return self.wrapped.get(dependency)

    def __call__(self, values):
        return self.wrapped(values)


def _auto_split_container(container):
    if isinstance(container, FakeContainer):
        return container
    if hasattr(container, "get"):
        return _AutoSplitContainer(container)
    return _AutoSplitContainer(_NoopContainer())


class _NoopContainer:
    def get(self, dependency):
        if dependency is ChineseDisplayFormatter:
            return ChineseDisplayFormatter("both", "zh")
        raise KeyError(dependency)

    def __call__(self, values):
        del values
        return DisplayRequest()


if __name__ == "__main__":
    unittest.main()


def _confirmed(view):
    return confirmed_unsplit_view(view.session_id, sessions=view.sessions, container=view.container, context=view.context)
