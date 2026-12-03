"""Tests for Discord edit workflow helpers."""

from __future__ import annotations
from anki_builder_app.interfaces.discord.workflows.preview_message import PreviewMessage
from anki_builder_app.audio.editing import AudioEditContext

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import discord
from functools import partial
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace
from anki_builder_app.concurrency.config import LookupWorkConfig, ProviderWorkConfig
from anki_builder_app.concurrency.execution import ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor

from anki_builder_app.libs.anki_connect.models import ExistingNote
from anki_builder_app.deck_content.models import AltFormPatch
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.templates import (
    EDIT_ACTION_REBUILD_CARD,
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
    TemplateEditAction,
)
from anki_builder_app.deck_content.workflows.note_state import (
    NoteEditState,
)
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePresenter
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate as IndexedCorpusExample,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
    CorpusSourceOption,
    CorpusSourcePolicy,
)
from anki_builder_app.content.examples import ExampleResult
from anki_builder_app.content.definition_lookup import (
    DefinitionLookupResult,
    DefinitionOverride,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    ExampleJudgementResult,
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionarySeed,
    PreparedSentenceAudioInput as GeneratedSentenceAudioInput,
    GeneratedWordAudioInput,
    LanguagePack,
    WordAudioInput,
)
from anki_builder_app.deck_content.workflows.editing.definition import (
    EditDefinitionService,
)
from anki_builder_app.deck_content.workflows.editing.examples import (
    EditExampleService,
)
from anki_builder_app.deck_content.workflows.editing.media import (
    delete_audio_file,
    parse_sound_filename,
)
from anki_builder_app.deck_content.workflows.editing.models import (
    SentenceAudioPreview,
)
from anki_builder_app.deck_content.workflows.editing.note_mutation import (
    EditNoteMutationService,
)
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator
from anki_builder_app.deck_content.workflows.editing.note_query import (
    EditNoteQueryService,
)
from anki_builder_app.deck_content.workflows.editing.rebuild import (
    EditRebuildService,
)
from anki_builder_app.deck_content.workflows.editing.sentence_audio import (
    EditSentenceAudioService,
)
from anki_builder_app.deck_content.workflows.editing.word_audio import (
    EditWordAudioService,
)
from anki_builder_app.interfaces.discord.edit_callbacks.scope import (
    DiscordEditCallbackScope,
)
from anki_builder_app.interfaces.discord.edit_sessions.core import EditSessionService
from anki_builder_app.interfaces.discord.edit_sessions.examples import (
    ExamplePickerSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.models import (
    EditSessionId,
)
from anki_builder_app.interfaces.discord.edit_sessions.rebuild import (
    RebuildSessionService,
)
from anki_builder_app.interfaces.discord.edit_sessions.sentence_audio import (
    SentenceAudioSessionService,
)
from anki_builder_app.interfaces.discord.workflows.edit_cards import EditCardView
from anki_builder_app.interfaces.discord.workflows.rebuild_cards import (
    RebuildConfirmView,
    RebuildSplitPromptView,
    send_rebuild_preview,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.examples import (
    RebuildSplitExampleSelectionView,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.modals import (
    RebuildCustomDefinitionModal,
)
from anki_builder_app.interfaces.discord.workflows.rebuild_split.schedule import (
    RebuildScheduleSelectionView,
)
from anki_builder_app.interfaces.discord.workflows import edit_image as _edit_image
from anki_builder_app.interfaces.discord.workflows.edit_word_audio import WordAudioModal
from anki_builder_app.interfaces.discord.workflows.edit_examples import (
    CustomExampleModal,
    EditCurrentExampleModal,
    ExampleSelectMenu,
    ExampleSelectView,
    ExampleSourceOnlyView,
    ExampleSourceSelectMenu,
)
from anki_builder_app.interfaces.discord.workflows.edit_sentence_audio import (
    SentenceAudioLoadingView,
    SentencePreviewView,
    SentencePronunciationModal,
    SentenceTextModal,
    sentence_preview_content,
)
from anki_builder_app.interfaces.discord.workflows.edit_definition import (
    DefinitionUpdatePreviewView,
    EditDefinitionModal,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    EXAMPLE_SOURCE_ALL,
    EXAMPLE_SOURCE_LLM,
    EXAMPLE_SOURCE_TATOEBA,
    SOURCE_TATOEBA,
    DefaultEditExampleProvider,
    EditExampleCandidate,
    EditExamplePicker,
    EditExampleSourceResult,
    _example_terms,
    _fetch_indexed_corpus_examples,
    _fetch_llm_generated_examples,
    _fetch_tatoeba_examples,
    _fetch_unfiltered_tatoeba_examples,
)
from anki_builder_app.content.corpora.indexed_examples import (
    EXAMPLE_SOURCE_GENERAL,
)
from anki_builder_app.deck_content.workflows.note_lookup import (
    EditLookupWorkflow,
    _matching_note_states,
    _multi_value_field_match,
    _state_matches_lookup_terms,
    find_notes_by_lookup_term,
    note_states_from_info,
)
from anki_builder_app.deck_content.workflows.rebuild import (
    RebuildPreview,
    ensure_rebuild_supported,
    normalize_example_html,
    rebuild_note_fields,
    rebuild_supported_notes,
    render_rebuilt_fields,
    should_preserve_existing_definition,
    should_preserve_existing_llm_definition,
)
from anki_builder_app.deck_content.workflows.selective_add_models import (
    CardScheduleSummary,
    SelectiveExampleCandidate,
)
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.language_packs import chinese_language_pack
from tests.helpers.repository_sessions import FixedRepositorySessions

from tests.helpers.discord_callbacks import (
    FakeDiscordInteraction,
    FakeDiscordMessage,
)
from tests.helpers.edit_card_views import (
    FakeLanguagePack,
    FakeRebuildSplitRuntime,
    FakeUiRuntime,
    SIMP_WUSHI,
    TRAD_WUSHI,
    _EditingServices,
    _RuntimeTemplateMixin,
    _edit_callback_scope,
    _example_candidate,
    _immediate_to_thread,
    _item_with_label,
    _rebuild_split_navigator,
    _runtime_provider,
    _sample_state,
    _store_edit_session,
    _store_rebuild_session,
    _text_input_set_value,
)


TEST_MEDIA_DIR = Path("runtime/test/media")


class FakeAudioFacade:
    """Minimal audio facade fake for edit runtime tests."""

    edit_context = AudioEditContext("zh", None)

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def synthesize_word(
        self,
        trad: str,
        pinyin: str = "",
        output_dir: str = "media",
        force_refresh: bool = False,
    ):
        self.calls.append(("word", trad, pinyin, output_dir, force_refresh))
        return "word-field", None

    def synthesize_sentence(
        self,
        sentence: str,
        term: str,
        pinyin: str,
        output_dir: str,
        force_refresh: bool = False,
    ):
        self.calls.append(
            ("sentence", sentence, term, pinyin, output_dir, force_refresh)
        )
        return "sentence-field", None

    def synthesize_raw(self, text: str, output_dir: str = "media"):
        self.calls.append(("raw", text, output_dir))
        return "raw-field", None

    def strip_html_for_tts(self, text: str) -> str:
        self.calls.append(("strip", text))
        return f"stripped:{text}"


class FakeSenseFallbackProvider:
    """Minimal local sense fallback provider fake for edit workflow tests."""

    def __init__(
        self,
        *,
        generation: ExampleGenerationResult | None = None,
        judgement: ExampleJudgementResult | None = None,
    ) -> None:
        self.generation = generation or ExampleGenerationResult(status="ok")
        self.judgement = judgement or ExampleJudgementResult(status="ok")
        self.generate_calls: list[dict[str, object]] = []
        self.judge_calls: list[dict[str, object]] = []

    def generate_definition(self, task, *, deadline_monotonic=None):
        raise AssertionError("edit example generation should not request definitions")

    def generate_examples(
        self, task, *, candidate_count=4, deadline_monotonic=None
    ) -> ExampleGenerationResult:
        self.generate_calls.append(
            {
                "task": task,
                "candidate_count": candidate_count,
                "deadline_monotonic": deadline_monotonic,
            }
        )
        return self.generation

    def judge_examples(
        self, task, generation, *, deadline_monotonic=None
    ) -> ExampleJudgementResult:
        self.judge_calls.append(
            {
                "task": task,
                "generation": generation,
                "deadline_monotonic": deadline_monotonic,
            }
        )
        return self.judgement


class FakeDefinitionLookupProvider:
    """Definition lookup fake for edit runtime tests."""

    def __init__(self, result: DefinitionLookupResult | None = None) -> None:
        self.result = result or DefinitionLookupResult(status="disabled")
        self.calls: list[dict[str, object]] = []

    def lookup(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms,
    ):
        self.calls.append(
            {
                "term": term,
                "primary": primary,
                "secondary": secondary,
                "part_of_speech": part_of_speech,
                "lookup_terms": tuple(lookup_terms),
            }
        )
        return self.result


class FakeIndexedCorpusExampleProvider:
    """Minimal indexed corpus example provider fake."""

    def __init__(self, result: list[IndexedCorpusExample] | None = None) -> None:
        self.result = result or []
        self.calls: list[CorpusExampleQuery] = []

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        return _corpus_source_registry(include_mnbvc=True).policies

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        self.calls.append(query)
        candidates = [
            candidate
            for candidate in self.result
            if query.enabled_source_ids is None
            or candidate.source_id in query.enabled_source_ids
        ]
        if query.max_results is not None:
            candidates = candidates[: query.max_results]
        return CorpusExampleLookupResult(tuple(candidates), ())


class FakeContentExampleProvider:
    """Minimal content example provider fake."""

    def __init__(
        self, result: ExampleResult | None | list[ExampleResult | None] = None
    ) -> None:
        self.results = list(result) if isinstance(result, list) else [result]
        self.calls: list[tuple[str, str, str, str]] = []

    def find(
        self, *, term: str, primary: str, secondary: str, pos: str
    ) -> ExampleResult | None:
        self.calls.append((term, primary, secondary, pos))
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


class FakeUpdateRepository:
    """Repository fake for editing mutation-service tests."""

    def __init__(self) -> None:
        self.profile = SimpleNamespace(profile_id="profile")
        self.sync_after_write = True
        self.calls: list[tuple] = []

    def store_media_path(self, path: Path) -> None:
        self.calls.append(("store_media_path", path.name))

    def ensure_note_revision(self, note_id: int, expected_revision: str) -> None:
        self.calls.append(("ensure_note_revision", note_id, expected_revision))

    def update_note_fields_after_revision_check(
        self,
        note_id: int,
        fields: dict[str, str],
        *,
        expected_revision: str,
    ) -> str:
        self.calls.append(("update_note_fields", note_id, dict(fields)))
        return f"{expected_revision}-updated"

    def sync_full(self) -> None:
        self.calls.append(("sync_full",))

    def store_media_data(self, filename: str, data: str) -> None:
        self.calls.append(("store_media_data", filename, data))

    def add_tags_after_revision_check(
        self,
        note_id: int,
        tags: list[str],
        *,
        expected_revision: str,
    ) -> str:
        self.calls.append(("add_tags", note_id, tuple(tags)))
        return f"{expected_revision}-tagged"


class FakeLookupRepository:
    """Repository fake for note lookup workflow tests."""

    def __init__(self) -> None:
        self.profile = StudyProfile(
            profile_id="lookup-profile",
            display_name="Lookup",
            anki_runtime_id="primary",
            deck_name="Deck",
            model_name="Model",
        )
        self.calls: list[tuple] = []

    def find_note_ids_by_model_field(
        self, field_name: str, lookup_term: str
    ) -> list[int]:
        self.calls.append(("find", field_name, lookup_term))
        if lookup_term == TRAD_WUSHI and field_name == "Traditional":
            return [1, 2]
        if lookup_term == SIMP_WUSHI and field_name == "Simplified":
            return [1]
        return []

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.calls.append(("notes_info", tuple(note_ids)))
        rows = [
            {
                "noteId": 1,
                "fields": {
                    "NoteKey": {"value": "key-1"},
                    "Traditional": {"value": TRAD_WUSHI},
                    "Simplified": {"value": SIMP_WUSHI},
                    "POS": {"value": "Verb"},
                    "Pinyin": {"value": "wushi"},
                },
            },
            {
                "noteId": 2,
                "fields": {
                    "NoteKey": {"value": "key-2"},
                    "Traditional": {"value": "other"},
                    "Simplified": {"value": "other"},
                },
            },
        ]
        return [row for row in rows if row["noteId"] in note_ids]


def _corpus_source_registry(
    *, include_mnbvc: bool = False
) -> CorpusExampleSourceRegistry:
    policies = [
        CorpusSourcePolicy(
            source_id=EXAMPLE_SOURCE_GENERAL,
            display_label="General corpora",
            source_type="sqlite_index",
            latency_class="sync",
            allowed_in_add_card_auto=True,
            allowed_in_edit_picker=True,
            requires_review_before_auto_apply=False,
        )
    ]
    if include_mnbvc:
        policies.append(
            CorpusSourcePolicy(
                source_id="mnbvc",
                display_label="MNBVC",
                source_type="local_mnbvc_index",
                latency_class="batch_background",
                allowed_in_add_card_auto=False,
                allowed_in_edit_picker=True,
                requires_review_before_auto_apply=True,
            )
        )
    return CorpusExampleSourceRegistry(tuple(policies))


class FakeEditExampleProvider:
    """Minimal edit example provider fake."""

    def __init__(self) -> None:
        self.result = (
            _example_candidate(
                "provider sentence",
                source="provider",
                source_filter=EXAMPLE_SOURCE_LLM,
                translation="provider translation",
            ),
        )
        self.calls: list[dict[str, object]] = []

    def source_options(self) -> tuple[CorpusSourceOption, ...]:
        return (
            CorpusSourceOption("all", "All sources"),
            CorpusSourceOption(EXAMPLE_SOURCE_LLM, "LLM"),
        )

    def source_label(self, source_filter: str) -> str:
        return "LLM" if source_filter == EXAMPLE_SOURCE_LLM else "All sources"

    def fetch(
        self,
        *,
        primary: str,
        secondary: str,
        part_of_speech: str,
        pronunciation: str,
        definition: str,
        definition_source: str,
        source_filter: str,
        example_terms: list[str],
        language_pack: LanguagePack,
        sense_fallback_provider: FakeSenseFallbackProvider,
    ) -> tuple[EditExampleCandidate, ...]:
        self.calls.append(
            {
                "primary": primary,
                "secondary": secondary,
                "part_of_speech": part_of_speech,
                "pronunciation": pronunciation,
                "definition": definition,
                "definition_source": definition_source,
                "source_filter": source_filter,
                "example_terms": example_terms,
                "language_pack": language_pack,
                "sense_fallback_provider": sense_fallback_provider,
            }
        )
        return self.result


_DEFAULT_REPOSITORY = object()


def _editing_services(
    *,
    repository=_DEFAULT_REPOSITORY,
    card_template=None,
    language_pack=None,
    audio_facade=None,
    example_provider=None,
    sense_fallback_provider=None,
    definition_lookup_provider=None,
) -> _EditingServices:
    template = card_template or ChineseVocabTemplate()
    pack = language_pack or FakeLanguagePack()
    audio = audio_facade or FakeAudioFacade()
    query = EditNoteQueryService(
        repository_sessions=FixedRepositorySessions(repository),
        card_template=template,
        language_pack=pack,
    )
    mutations = EditNoteMutationService(
        repository=repository,
        sync_coordinator=ImmediateMutationSyncCoordinator(),
    )
    sentence_audio = EditSentenceAudioService(
        query=query,
        mutations=mutations,
        language_pack=pack,
        audio_facade=audio,
        media_dir=TEST_MEDIA_DIR,
    )
    return _EditingServices(
        query=query,
        mutations=mutations,
        definitions=EditDefinitionService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            definition_lookup_provider=definition_lookup_provider
            or FakeDefinitionLookupProvider(),
        ),
        examples=EditExampleService(
            query=query,
            sentence_audio=sentence_audio,
            language_pack=pack,
            example_provider=example_provider
            or DefaultEditExampleProvider(
                FakeIndexedCorpusExampleProvider(),
                _corpus_source_registry(),
                FakeContentExampleProvider(),
            ),
            sense_fallback_provider=sense_fallback_provider
            or FakeSenseFallbackProvider(),
        ),
        rebuild=EditRebuildService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            audio_facade=audio,
            media_dir=TEST_MEDIA_DIR,
        ),
        sentence_audio=sentence_audio,
        word_audio=EditWordAudioService(
            query=query,
            mutations=mutations,
            language_pack=pack,
            audio_facade=audio,
            media_dir=TEST_MEDIA_DIR,
        ),
        language_pack=pack,
    )


class FakeSplitSiblingRepository:
    """Repository fake for split-family sibling lookup tests."""

    def __init__(self, notes: dict[str, tuple[int, dict[str, str]]]) -> None:
        self.profile = SimpleNamespace(
            resolved_lookup_deck_name="Deck",
            deck_name="Deck",
        )
        self.notes = notes
        self.calls: list[tuple] = []

    def find_existing_notes(
        self,
        *,
        note_keys=(),
        note_key_prefixes=(),
        deck_name=None,
    ) -> dict[str, ExistingNote]:
        self.calls.append(
            (
                "find_existing_notes",
                tuple(note_keys),
                tuple(note_key_prefixes),
                deck_name,
            )
        )
        return {
            note_key: ExistingNote(note_id=note_id, card_ids=[note_id + 1000])
            for note_key, (note_id, _fields) in self.notes.items()
        }

    def notes_info(self, note_ids: list[int]) -> list[dict]:
        self.calls.append(("notes_info", tuple(note_ids)))
        rows = []
        for note_key, (note_id, fields) in self.notes.items():
            if note_id not in note_ids:
                continue
            rows.append(
                {
                    "noteId": note_id,
                    "fields": {
                        **{key: {"value": value} for key, value in fields.items()},
                        "NoteKey": {"value": note_key},
                    },
                }
            )
        return rows


def _sentence_preview_view(
    session_id: EditSessionId,
    sessions: EditSessionService,
    *,
    sentence_text: str,
    example_html: str,
    example_source: str,
    audio_field: str,
    audio_path: Path,
    original_audio_field: str,
    edit_message: FakeDiscordMessage,
    callback_scope: DiscordEditCallbackScope,
    presenter: DiscordMessagePresenter,
    example_flag: str = "",
) -> SentencePreviewView:
    sentence_sessions = SentenceAudioSessionService(sessions.store)
    _, current = sentence_sessions.set(
        session_id,
        SentenceAudioPreview(
            sentence_text=sentence_text,
            pronunciation_text=sentence_text,
            example_html=example_html,
            example_source=example_source,
            example_flag=example_flag,
            audio_field=audio_field,
            audio_path=audio_path,
            original_audio_field=original_audio_field,
        ),
    )
    return SentencePreviewView(
        session_id,
        current.revision,
        edit_message,
        sessions=sessions,
        sentence_sessions=sentence_sessions,
        callback_scope=callback_scope,
        presenter=presenter,
        view_factory=EditCardView,
        preview_message=PreviewMessage(FakeDiscordMessage(), current.revision),
    )


def _set_select_values(select, values: list[str]) -> None:
    select._values = values


class DiscordEditWorkflowTests(unittest.TestCase):
    """Verify pure helpers used by Discord edit workflows."""

    def test_normalize_example_html_highlights_plain_sentence(self) -> None:
        self.assertEqual(
            normalize_example_html(
                f"{TRAD_WUSHI} \u7684\u65b9\u6cd5", [TRAD_WUSHI, SIMP_WUSHI]
            ),
            f'<b><span style="color: #e8a0a0;">{TRAD_WUSHI}</span></b> \u7684\u65b9\u6cd5',
        )

    def test_normalize_example_html_repairs_escaped_markup(self) -> None:
        self.assertEqual(
            normalize_example_html(
                f"&lt;b&gt;{TRAD_WUSHI}&lt;/b&gt; \u7684\u65b9\u6cd5",
                [TRAD_WUSHI],
            ),
            f'<b><span style="color: #e8a0a0;">{TRAD_WUSHI}</span></b> \u7684\u65b9\u6cd5',
        )

    def test_edit_services_formats_example_with_language_pack(self) -> None:
        runtime = _editing_services(language_pack=FakeLanguagePack())

        self.assertEqual(
            runtime.sentence_audio.format_example_html(
                "example", "trad", "simp"
            ),
            "fake:example:trad:simp",
        )

    def test_edit_services_prepares_word_audio_with_language_pack(self) -> None:
        runtime = _editing_services(language_pack=FakeLanguagePack())

        self.assertEqual(
            runtime.word_audio.prepare_input("raw"),
            WordAudioInput(
                display_pronunciation="display:raw",
                tts_input="tts:raw",
                anki_field_updates={"Pinyin": "display:raw"},
            ),
        )

    def test_edit_services_prepares_sentence_audio_with_language_pack(self) -> None:
        runtime = _editing_services(language_pack=FakeLanguagePack())

        self.assertEqual(
            runtime.sentence_audio.prepare_input("raw sentence"),
            "sentence:raw sentence",
        )

    def test_edit_services_uses_language_pack_example_lookup_terms(self) -> None:
        runtime = _editing_services(language_pack=FakeLanguagePack())

        self.assertEqual(
            runtime.language_pack.example_lookup_terms(
                "primary", "secondary", "term"
            ),
            ["terms:term:primary:secondary"],
        )

    def test_lookup_workflow_uses_repository_template_and_language_pack_boundaries(
        self,
    ) -> None:
        repository = FakeLookupRepository()
        template = ChineseVocabTemplate()
        language_pack = chinese_language_pack()
        profile = repository.profile

        states = find_notes_by_lookup_term(
            TRAD_WUSHI,
            repository=repository,
            card_template=template,
            language_pack=language_pack,
        )
        workflow = EditLookupWorkflow(
            profile=profile,
            repository=repository,
            card_template=template,
            language_pack=language_pack,
        )
        workflow_states = workflow.find_notes_by_lookup_term(TRAD_WUSHI)
        runtime = _editing_services(
            repository=repository, card_template=template, language_pack=language_pack
        )
        runtime_states = runtime.query.find_notes_by_lookup_term(TRAD_WUSHI)

        self.assertEqual([state.note_id for state in states], [1])
        self.assertEqual([state.profile_id for state in states], ["lookup-profile"])
        self.assertEqual([state.note_id for state in workflow_states], [1])
        self.assertEqual([state.note_id for state in runtime_states], [1])
        self.assertIn(("notes_info", (1, 2)), repository.calls)

    def test_edit_services_rejects_template_mismatch_and_handles_unsplit_state(
        self,
    ) -> None:
        runtime = _editing_services(example_provider=FakeEditExampleProvider())
        state = _sample_state()

        self.assertIs(runtime.query.card_template_for_state(state), runtime.query.card_template)
        self.assertEqual(runtime.query.template_values(state).primary, TRAD_WUSHI)
        self.assertNotIn("Sense:", runtime.query.format_edit_card(state))
        self.assertEqual(runtime.query.find_split_siblings(state), [])
        self.assertEqual(
            [option.source_id for option in runtime.examples.source_options()],
            [EXAMPLE_SOURCE_ALL, EXAMPLE_SOURCE_LLM],
        )
        self.assertEqual(runtime.examples.source_label(EXAMPLE_SOURCE_LLM), "LLM")

        mismatched_state = NoteEditState(
            note_id=2,
            note_key="key",
            revision="test-revision",
            fields={},
            template_id="different-template",
        )
        with self.assertRaisesRegex(ValueError, "does not match active template"):
            runtime.query.card_template_for_state(mismatched_state)

    def test_edit_services_formats_strict_sense_card_with_sense_index(self) -> None:
        base_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
        state = NoteEditState(
            note_id=1,
            note_key=base_key + "\u241fs2",
            revision="test-revision",
            fields={
                "NoteKey": base_key + "\u241fs2",
                "Traditional": TRAD_WUSHI,
                "Simplified": SIMP_WUSHI,
                "POS": "Verb",
                "Pinyin": "wushi",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        runtime = _editing_services()

        rendered = runtime.query.format_edit_card(state)

        self.assertIn("Sense: `2`", rendered)

    def test_edit_services_finds_strict_split_siblings_for_same_family(self) -> None:
        base_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
        other_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fnoun\u241fwushi\u241fs1"
        repository = FakeSplitSiblingRepository(
            {
                base_key + "\u241fs2": (
                    12,
                    {
                        "Traditional": TRAD_WUSHI,
                        "Simplified": SIMP_WUSHI,
                        "POS": "Verb",
                        "Pinyin": "wushi",
                        "Definition": "second sense",
                    },
                ),
                other_key: (
                    13,
                    {
                        "Traditional": TRAD_WUSHI,
                        "Simplified": SIMP_WUSHI,
                        "POS": "Noun",
                        "Pinyin": "wushi",
                        "Definition": "other family",
                    },
                ),
                base_key + "\u241fs1": (
                    11,
                    {
                        "Traditional": TRAD_WUSHI,
                        "Simplified": SIMP_WUSHI,
                        "POS": "Verb",
                        "Pinyin": "wushi",
                        "Definition": "first sense",
                    },
                ),
            }
        )
        runtime = _editing_services(repository=repository)
        state = NoteEditState(
            note_id=12,
            note_key=base_key + "\u241fs2",
            revision="test-revision",
            fields={"NoteKey": base_key + "\u241fs2"},
            template_id=ChineseVocabTemplate().template_id,
        )

        siblings = runtime.query.find_split_siblings(state)

        self.assertEqual([sibling.note_id for sibling in siblings], [11, 12])
        self.assertEqual(
            [sibling.note_key for sibling in siblings],
            [base_key + "\u241fs1", base_key + "\u241fs2"],
        )
        self.assertTrue(
            any(call[0] == "find_existing_notes" for call in repository.calls)
        )
        self.assertIn(("notes_info", (11, 12)), repository.calls)

    def test_edit_card_view_shows_sibling_button_only_for_strict_notes(self) -> None:
        base_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
        presenter = DiscordMessagePresenter()
        split_state = NoteEditState(
            note_id=1,
            note_key=base_key + "\u241fs1",
            revision="test-revision",
            fields={"NoteKey": base_key + "\u241fs1"},
            template_id=ChineseVocabTemplate().template_id,
        )
        unsplit_state = NoteEditState(
            note_id=2,
            note_key=base_key,
            revision="test-revision",
            fields={"NoteKey": base_key},
            template_id=ChineseVocabTemplate().template_id,
        )

        split_session_id, split_sessions = _store_edit_session(split_state)
        unsplit_session_id, unsplit_sessions = _store_edit_session(unsplit_state)
        split_scope = _edit_callback_scope(_editing_services(), split_sessions)
        unsplit_scope = _edit_callback_scope(
            _editing_services(), unsplit_sessions
        )
        split_labels = {
            getattr(child, "label", "")
            for child in EditCardView(
                split_session_id,
                split_sessions,
                callback_scope=split_scope,
                presenter=presenter,
            ).children
        }
        unsplit_labels = {
            getattr(child, "label", "")
            for child in EditCardView(
                unsplit_session_id,
                unsplit_sessions,
                callback_scope=unsplit_scope,
                presenter=presenter,
            ).children
        }

        self.assertIn("View Siblings", split_labels)
        self.assertNotIn("View Siblings", unsplit_labels)

    def test_template_and_note_matching_helpers_use_current_template_contract(
        self,
    ) -> None:
        template = ChineseVocabTemplate()
        fields = {
            "NoteKey": "key",
            "Traditional": TRAD_WUSHI,
            "Simplified": SIMP_WUSHI,
            "AltForms": "foo  /  bar",
            "Definition": "<b>" + "x" * 120 + "</b>",
        }
        state = NoteEditState.from_template(
            note_id=1,
            fields=fields,
            revision="test-revision",
            card_template=template,
        )

        self.assertTrue(
            _multi_value_field_match(
                fields["AltForms"], {"bar"}, template.multi_value_separator
            )
        )
        self.assertTrue(_state_matches_lookup_terms(state, {TRAD_WUSHI}, template))
        self.assertTrue(_state_matches_lookup_terms(state, {"bar"}, template))

        info = [
            {"noteId": "bad", "fields": fields},
            {
                "noteId": 1,
                "fields": {key: {"value": value} for key, value in fields.items()},
            },
            {"noteId": 2, "fields": {"Traditional": {"value": "other"}}},
        ]
        states = note_states_from_info(info, template, profile_id="profile")
        self.assertEqual([item.note_id for item in states], [1, 2])
        self.assertEqual(
            _matching_note_states(info, ["bar"], template, profile_id="profile")[
                0
            ].note_id,
            1,
        )

    def test_rebuild_supported_notes_filters_by_active_runtime_template(self) -> None:
        supported = NoteEditState(
            note_id=1,
            note_key="one",
            fields={},
            revision="test-revision",
            template_id=ChineseVocabTemplate().template_id,
        )
        unsupported_template = CardTemplate(
            template_id="no-rebuild",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
        )
        unsupported = NoteEditState(
            note_id=2,
            note_key="two",
            fields={},
            revision="test-revision",
            template_id=unsupported_template.template_id,
        )

        class RuntimeForFilter:
            def card_template_for_state(self, state: NoteEditState):
                return (
                    unsupported_template
                    if state.note_id == 2
                    else ChineseVocabTemplate()
                )

        self.assertEqual(
            rebuild_supported_notes([supported, unsupported], RuntimeForFilter()),
            [supported],
        )
        with self.assertRaisesRegex(ValueError, "does not support rebuild"):
            ensure_rebuild_supported(unsupported_template)

    def test_low_level_example_fetch_helpers_handle_filters_errors_and_dedupes(
        self,
    ) -> None:
        results: list[EditExampleCandidate] = []
        seen: set[str] = set()
        corpus_provider = FakeIndexedCorpusExampleProvider(
            [
                IndexedCorpusExample(
                    text="corpus one",
                    translation="translation",
                    source="General",
                    source_id=EXAMPLE_SOURCE_GENERAL,
                    lookup_term="term",
                    example_source="corpus",
                    example_flag="GEN",
                    source_type="sqlite_index",
                    latency_class="sync",
                )
            ]
        )
        _fetch_indexed_corpus_examples(
            ["term"],
            "Verb",
            results,
            seen,
            EXAMPLE_SOURCE_ALL,
            corpus_provider=corpus_provider,
            source_registry=_corpus_source_registry(),
            deadline_monotonic=float("inf"),
        )
        self.assertEqual(results[0].text, "corpus one")

        class RaisingCorpusProvider:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc

            def lookup(self, query):
                raise self.exc

        with patch("builtins.print"):
            _fetch_indexed_corpus_examples(
                ["term"],
                "Verb",
                results,
                seen,
                EXAMPLE_SOURCE_ALL,
                corpus_provider=RaisingCorpusProvider(ImportError("missing")),
                source_registry=_corpus_source_registry(),
                deadline_monotonic=float("inf"),
            )
            _fetch_indexed_corpus_examples(
                ["term"],
                "Verb",
                results,
                seen,
                EXAMPLE_SOURCE_ALL,
                corpus_provider=RaisingCorpusProvider(RuntimeError("boom")),
                source_registry=_corpus_source_registry(),
                deadline_monotonic=float("inf"),
            )

        tatoeba = FakeContentExampleProvider(
            [
                ExampleResult("tatoeba one", "translation", SOURCE_TATOEBA),
                ExampleResult("tatoeba two", "translation", SOURCE_TATOEBA),
            ]
        )
        _fetch_tatoeba_examples(
            ["term"], "Verb", results, seen, EXAMPLE_SOURCE_TATOEBA, provider=tatoeba
        )
        _fetch_unfiltered_tatoeba_examples(
            ["term"], results, seen, EXAMPLE_SOURCE_TATOEBA, provider=tatoeba
        )
        self.assertEqual(
            tatoeba.calls, [("term", "term", "", "Verb"), ("term", "term", "", "")]
        )
        self.assertIn("tatoeba one", {item.text for item in results})
        self.assertIn("tatoeba two", {item.text for item in results})

        with patch("builtins.print"):
            _fetch_tatoeba_examples(
                ["term"],
                "Verb",
                results,
                seen,
                EXAMPLE_SOURCE_TATOEBA,
                provider=FakeContentExampleProvider([RuntimeError("bad")]),
            )

    def test_llm_fetch_helper_skips_when_not_applicable_or_generation_not_reviewable(
        self,
    ) -> None:
        results = [_example_candidate("existing")]
        provider = FakeSenseFallbackProvider()
        _fetch_llm_generated_examples(
            "trad",
            "simp",
            "Verb",
            "pin",
            "definition",
            "dictionary",
            results,
            {"existing"},
            provider,
            source_filter=EXAMPLE_SOURCE_LLM,
        )
        self.assertEqual(provider.generate_calls, [])

        results = []
        _fetch_llm_generated_examples(
            "trad",
            "simp",
            "Verb",
            "pin",
            "definition",
            "dictionary",
            results,
            set(),
            provider,
            source_filter=EXAMPLE_SOURCE_GENERAL,
        )
        self.assertEqual(provider.generate_calls, [])

        provider = FakeSenseFallbackProvider(
            generation=ExampleGenerationResult(status="disabled")
        )
        _fetch_llm_generated_examples(
            "trad",
            "simp",
            "Verb",
            "pin",
            "definition",
            "dictionary",
            results,
            set(),
            provider,
            source_filter=EXAMPLE_SOURCE_LLM,
        )
        self.assertEqual(results, [])

    def test_media_helpers_parse_and_cleanup_audio(self) -> None:
        self.assertEqual(parse_sound_filename("[sound:test.mp3]"), "test.mp3")
        self.assertIsNone(parse_sound_filename("not sound"))
        self.assertEqual(
            sentence_preview_content("sentence", "custom", "pronunciation"),
            "Preview sentence audio:\n> sentence\nSource: `custom`\nPronunciation override: `pronunciation`",
        )

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio = root / "test.mp3"
            audio.write_text("audio", encoding="utf-8")
            with patch("builtins.print"):
                delete_audio_file("[sound:test.mp3]", [root], protected_paths=[audio])
            self.assertTrue(audio.exists())
            with patch("builtins.print"):
                delete_audio_file("[sound:test.mp3]", [root])
            self.assertFalse(audio.exists())

    def test_edit_services_repository_updates_use_injected_repository(self) -> None:
        repository = FakeUpdateRepository()
        runtime = _editing_services(repository=repository)

        with TemporaryDirectory() as temp_dir:
            media = Path(temp_dir) / "media.mp3"
            media.write_text("audio", encoding="utf-8")
            first = NoteEditState(10, "first", {}, "revision-10")
            second = NoteEditState(11, "second", {}, "revision-11")
            image_state = NoteEditState(12, "image", {}, "revision-12")
            tag_state = NoteEditState(13, "tags", {}, "revision-13")
            runtime.mutations.update_fields(
                first,
                {"Field": "Value"},
                [media],
                sync=True,
                mutation_identity=MutationIdentity("first-update"),
            )
            runtime.mutations.update_fields(
                second,
                {"Field": "No Sync"},
                sync=False,
                mutation_identity=MutationIdentity("compound-update"),
            )
            image_result = runtime.mutations.update_image_field(
                image_state,
                "Image",
                "front.png",
                b"image",
                mutation_identity=MutationIdentity("compound-update"),
            )
            runtime.mutations.add_tags(
                tag_state,
                ["one", "two"],
                mutation_identity=MutationIdentity("tag-update"),
            )
            runtime.mutations.sync(
                mutation_identity=MutationIdentity("explicit-sync")
            )

        html = image_result.fields["Image"]
        self.assertEqual(html, '<img src="front.png">')
        self.assertIn(("store_media_path", "media.mp3"), repository.calls)
        self.assertIn(("update_note_fields", 10, {"Field": "Value"}), repository.calls)
        self.assertIn(
            ("update_note_fields", 11, {"Field": "No Sync"}), repository.calls
        )
        self.assertIn(("store_media_data", "front.png", "aW1hZ2U="), repository.calls)
        self.assertIn(
            ("update_note_fields", 12, {"Image": '<img src="front.png">'}),
            repository.calls,
        )
        self.assertIn(("add_tags", 13, ("one", "two")), repository.calls)
        self.assertEqual(repository.calls.count(("sync_full",)), 5)

    def test_edit_services_fetch_examples_uses_injected_example_provider(self) -> None:
        language_pack = FakeLanguagePack()
        sense_fallback_provider = FakeSenseFallbackProvider()
        example_provider = FakeEditExampleProvider()
        runtime = _editing_services(
            language_pack=language_pack,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
        )

        state = _sample_state()
        state.fields.update(
            {
                "Traditional": "trad",
                "Simplified": "simp",
                "PartOfSpeech": "Verb",
                "Pinyin": "pin",
                "Definition": "definition",
                "DefinitionSource": "dictionary",
            }
        )
        picker = runtime.examples.create_picker(
            state,
            EXAMPLE_SOURCE_LLM,
        )

        self.assertEqual(picker.candidates, example_provider.result)
        self.assertEqual(len(example_provider.calls), 1)
        call = example_provider.calls[0]
        self.assertEqual(call["primary"], "trad")
        self.assertEqual(call["secondary"], "simp")
        self.assertEqual(call["part_of_speech"], "Verb")
        self.assertEqual(call["pronunciation"], "pin")
        self.assertEqual(call["definition"], "definition")
        self.assertEqual(call["definition_source"], "dictionary")
        self.assertEqual(call["source_filter"], EXAMPLE_SOURCE_LLM)
        self.assertEqual(call["example_terms"], ["terms:trad:trad:simp"])
        self.assertIs(call["language_pack"], language_pack)
        self.assertIs(call["sense_fallback_provider"], sense_fallback_provider)

    def test_default_edit_example_provider_uses_supplied_corpus_provider(self) -> None:
        corpus_provider = FakeIndexedCorpusExampleProvider(
            [
                IndexedCorpusExample(
                    text="corpus sentence",
                    translation="corpus translation",
                    source="UNPC",
                    source_id=EXAMPLE_SOURCE_GENERAL,
                    lookup_term="term",
                    example_source="corpus",
                    example_flag="UNPC",
                    source_type="sqlite_index",
                    latency_class="sync",
                )
            ]
        )
        provider = DefaultEditExampleProvider(
            corpus_provider, _corpus_source_registry(), FakeContentExampleProvider()
        )

        examples = provider.fetch(
            primary="trad",
            secondary="simp",
            part_of_speech="Verb",
            pronunciation="",
            definition="",
            definition_source="missing",
            source_filter=EXAMPLE_SOURCE_GENERAL,
            example_terms=["term"],
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
        )

        self.assertEqual(
            examples,
            (
                _example_candidate(
                    "corpus sentence",
                    source="UNPC",
                    source_filter=EXAMPLE_SOURCE_GENERAL,
                    translation="corpus translation",
                    example_source="corpus",
                    example_flag="UNPC",
                ),
            ),
        )
        self.assertEqual(len(corpus_provider.calls), 1)
        call = corpus_provider.calls[0]
        self.assertEqual(call.terms, ("term",))
        self.assertEqual(call.pos, "Verb")
        self.assertEqual(call.enabled_source_ids, frozenset({EXAMPLE_SOURCE_GENERAL}))
        self.assertEqual(call.max_results, 7)
        self.assertGreater(call.deadline_monotonic, 0)
        self.assertEqual(call.log_prefix, "edit")
        self.assertTrue(call.log_missing_indexes)

    def test_default_edit_example_provider_source_options_come_from_registry(
        self,
    ) -> None:
        provider = DefaultEditExampleProvider(
            FakeIndexedCorpusExampleProvider(),
            _corpus_source_registry(include_mnbvc=True),
            FakeContentExampleProvider(),
        )

        self.assertEqual(
            [(option.source_id, option.label) for option in provider.source_options()],
            [
                ("all", "All sources"),
                (EXAMPLE_SOURCE_GENERAL, "General corpora"),
                ("mnbvc", "MNBVC"),
                (EXAMPLE_SOURCE_TATOEBA, "Tatoeba"),
                (EXAMPLE_SOURCE_LLM, "LLM"),
            ],
        )
        self.assertEqual(provider.source_label("mnbvc"), "MNBVC")
        self.assertEqual(provider.source_label(EXAMPLE_SOURCE_LLM), "LLM")

    def test_default_edit_example_provider_uses_supplied_sense_fallback_provider(
        self,
    ) -> None:
        generation = ExampleGenerationResult(
            status="ok",
            candidates=(
                LlmGeneratedExampleCandidate(
                    zh="\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002",
                    rationale="verb usage",
                ),
            ),
        )
        judgement = ExampleJudgementResult(
            status="ok",
            row_decision="llm_review_candidate",
            candidates=(
                LlmJudgedExampleCandidate(
                    zh="\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002",
                    decision="review_candidate",
                    sense_match_score=0.95,
                    pos_match_score=0.9,
                    naturalness_score=0.9,
                    study_value_score=0.8,
                    ambiguity_score=0.1,
                ),
            ),
        )
        sense_fallback_provider = FakeSenseFallbackProvider(
            generation=generation, judgement=judgement
        )
        provider = DefaultEditExampleProvider(
            FakeIndexedCorpusExampleProvider(),
            _corpus_source_registry(),
            FakeContentExampleProvider(),
        )

        examples = provider.fetch(
            primary="\u8a8d\u540c",
            secondary="\u8ba4\u540c",
            part_of_speech="Verb",
            pronunciation="pin",
            definition="<b>definition</b>",
            definition_source="dictionary",
            source_filter=EXAMPLE_SOURCE_LLM,
            example_terms=["\u8a8d\u540c"],
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=sense_fallback_provider,
        )

        self.assertEqual(
            examples,
            (
                _example_candidate(
                    "\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002",
                    source=LLM_GENERATED_EXAMPLE_SOURCE,
                    source_filter=EXAMPLE_SOURCE_LLM,
                    example_source=LLM_GENERATED_EXAMPLE_SOURCE,
                    example_flag=LLM_GENERATED_EXAMPLE_FLAG,
                ),
            ),
        )
        self.assertEqual(len(sense_fallback_provider.generate_calls), 1)
        task = sense_fallback_provider.generate_calls[0]["task"]
        self.assertEqual(task.term, "\u8a8d\u540c")
        self.assertEqual(task.primary, "\u8a8d\u540c")
        self.assertEqual(task.secondary, "\u8ba4\u540c")
        self.assertEqual(task.part_of_speech, "Verb")
        self.assertEqual(task.definition, "definition")
        self.assertEqual(
            task.notes,
            "Discord edit example picker for the current card. Definition source: dictionary.",
        )
        self.assertEqual(
            sense_fallback_provider.judge_calls[0]["generation"], generation
        )

    def test_default_edit_example_provider_hides_rejected_generated_examples(
        self,
    ) -> None:
        generation = ExampleGenerationResult(
            status="ok",
            candidates=(
                LlmGeneratedExampleCandidate(
                    zh="\u4ed6\u5f88\u6709\u8a8d\u540c\u611f\u3002"
                ),
            ),
        )
        judgement = ExampleJudgementResult(
            status="ok",
            row_decision="no_good_llm_candidate",
            candidates=(
                LlmJudgedExampleCandidate(
                    zh="\u4ed6\u5f88\u6709\u8a8d\u540c\u611f\u3002",
                    decision="reject",
                    sense_match_score=0.2,
                    pos_match_score=0.1,
                    naturalness_score=0.8,
                    study_value_score=0.1,
                    ambiguity_score=0.9,
                ),
            ),
        )
        sense_fallback_provider = FakeSenseFallbackProvider(
            generation=generation, judgement=judgement
        )
        provider = DefaultEditExampleProvider(
            FakeIndexedCorpusExampleProvider(),
            _corpus_source_registry(),
            FakeContentExampleProvider(),
        )

        examples = provider.fetch(
            primary="\u8a8d\u540c",
            secondary="\u8ba4\u540c",
            part_of_speech="Verb",
            pronunciation="pin",
            definition="definition",
            definition_source="dictionary",
            source_filter=EXAMPLE_SOURCE_LLM,
            example_terms=["\u8a8d\u540c"],
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=sense_fallback_provider,
        )

        self.assertEqual(examples, ())

    def test_default_edit_example_provider_uses_supplied_tatoeba_provider(self) -> None:
        tatoeba_provider = FakeContentExampleProvider(
            [
                None,
                ExampleResult(
                    text="unfiltered sentence",
                    translation="translation",
                    source=EXAMPLE_SOURCE_TATOEBA,
                    flag="",
                ),
            ]
        )
        provider = DefaultEditExampleProvider(
            FakeIndexedCorpusExampleProvider(),
            _corpus_source_registry(),
            tatoeba_provider,
        )

        examples = provider.fetch(
            primary="trad",
            secondary="simp",
            part_of_speech="Verb",
            pronunciation="pin",
            definition="definition",
            definition_source="dictionary",
            source_filter=EXAMPLE_SOURCE_TATOEBA,
            example_terms=["trad"],
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
        )

        self.assertEqual(
            tatoeba_provider.calls,
            [("trad", "trad", "", "Verb"), ("trad", "trad", "", "")],
        )
        self.assertEqual(
            examples,
            (
                _example_candidate(
                    "unfiltered sentence",
                    source="tatoeba (unfiltered)",
                    source_filter=EXAMPLE_SOURCE_TATOEBA,
                    translation="translation",
                    example_source="tatoeba",
                    example_flag="unfiltered",
                ),
            ),
        )

    def test_edit_services_fetch_examples_uses_injected_sense_fallback_provider(
        self,
    ) -> None:
        sense_fallback_provider = FakeSenseFallbackProvider(
            generation=ExampleGenerationResult(
                status="ok",
                candidates=(LlmGeneratedExampleCandidate(zh="runtime sentence"),),
            ),
            judgement=ExampleJudgementResult(
                status="ok",
                row_decision="llm_review_candidate",
                candidates=(
                    LlmJudgedExampleCandidate(
                        zh="runtime sentence",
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
        runtime = _editing_services(
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=sense_fallback_provider,
        )

        state = _sample_state()
        state.fields.update(
            {
                "Traditional": "trad",
                "Simplified": "simp",
                "PartOfSpeech": "Verb",
                "Pinyin": "pin",
                "Definition": "definition",
                "DefinitionSource": "dictionary",
            }
        )
        picker = runtime.examples.create_picker(
            state,
            EXAMPLE_SOURCE_LLM,
        )

        self.assertEqual(picker.candidates[0].text, "runtime sentence")
        self.assertEqual(len(sense_fallback_provider.generate_calls), 1)
        self.assertEqual(
            sense_fallback_provider.generate_calls[0]["task"].primary, "trad"
        )

    def test_default_edit_example_provider_returns_when_corpus_fills_result_limit(
        self,
    ) -> None:
        corpus_provider = FakeIndexedCorpusExampleProvider(
            [
                IndexedCorpusExample(
                    text=f"corpus {index}",
                    translation="translation",
                    source="General",
                    source_id=EXAMPLE_SOURCE_GENERAL,
                    lookup_term="term",
                    example_source="corpus",
                    example_flag="GEN",
                    source_type="sqlite_index",
                    latency_class="sync",
                )
                for index in range(9)
            ]
        )
        tatoeba_provider = FakeContentExampleProvider(
            ExampleResult("should not be used", "", SOURCE_TATOEBA)
        )
        provider = DefaultEditExampleProvider(
            corpus_provider,
            _corpus_source_registry(),
            tatoeba_provider,
        )

        examples = provider.fetch(
            primary="trad",
            secondary="simp",
            part_of_speech="Verb",
            pronunciation="pin",
            definition="definition",
            definition_source="dictionary",
            source_filter=EXAMPLE_SOURCE_GENERAL,
            example_terms=["term"],
            language_pack=FakeLanguagePack(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
        )

        self.assertEqual(len(examples), 7)
        self.assertEqual(tatoeba_provider.calls, [])

    def test_edit_services_synthesizes_audio_with_audio_facade(self) -> None:
        audio_facade = FakeAudioFacade()
        runtime = _editing_services(
            language_pack=FakeLanguagePack(),
            audio_facade=audio_facade,
        )

        self.assertEqual(
            runtime.rebuild.synthesize_word_audio(
                "term", "pronunciation", "media-dir", force_refresh=True
            ),
            ("word-field", None),
        )
        self.assertEqual(
            runtime.rebuild.synthesize_sentence_audio(
                "sentence", "term", "pronunciation", "sent-dir"
            ),
            ("sentence-field", None),
        )
        self.assertEqual(
            runtime.sentence_audio.strip_html_for_tts("<b>x</b>"),
            "stripped:<b>x</b>",
        )
        self.assertEqual(
            audio_facade.calls,
            [
                ("word", "term", "pronunciation", "media-dir", True),
                ("sentence", "sentence", "term", "pronunciation", "sent-dir", False),
                ("strip", "<b>x</b>"),
            ],
        )

    def test_example_terms_uses_supplied_language_pack(self) -> None:
        self.assertEqual(
            _example_terms("primary", "secondary", "term", FakeLanguagePack()),
            ["terms:term:primary:secondary"],
        )

    def test_llm_definition_preservation_accepts_marker_variants(self) -> None:
        template = ChineseVocabTemplate()
        marker_fields = [
            {"DefinitionSource": "LLM"},
            {"DefinitionSource": "llm-cache"},
            {"DefinitionFlag": "LLM-generated"},
            {"DefinitionFlag": "AI-generated"},
            {"Definition": "<span>LLM-generated</span> practical"},
        ]

        for fields in marker_fields:
            with self.subTest(fields=fields):
                self.assertTrue(
                    should_preserve_existing_llm_definition(fields, "missing", template)
                )

    def test_llm_definition_preservation_does_not_block_wiktionary(self) -> None:
        template = ChineseVocabTemplate()
        fields = {"DefinitionSource": "LLM", "DefinitionFlag": "LLM-generated"}

        self.assertFalse(
            should_preserve_existing_llm_definition(fields, "wiktionary", template)
        )

    def test_rebuild_field_rendering_uses_chinese_template(self) -> None:
        fields = render_rebuilt_fields(
            primary="a&b",
            secondary="<simp>",
            part_of_speech_label="Verb & Noun",
            part_of_speech_key="verb",
            pronunciation="pin <yin>",
            word_audio_field="[sound:word.mp3]",
            sentence_audio_field="[sound:sent.mp3]",
            example_html="<b>example</b>",
            example_translation="",
            example_source="corpus & source",
            example_flag="flag<1>",
            definitions=("one <two>",),
            definition_source="wiktionary&",
            definition_flag="",
            definition_html_override=None,
            image_field='<img src="back.png">',
            image_front_field='<img src="front.png">',
            usage_notes="<p>notes</p>",
            alt_forms_field="a|b & c",
            source="http://example.test/?a=1&b=2",
            language_pack=chinese_language_pack(),
            template=ChineseVocabTemplate(),
        )

        self.assertEqual(fields["NoteKey"], "a&b\u241f<simp>\u241fverb\u241fpin <yin>")
        self.assertEqual(fields["Traditional"], "a&amp;b")
        self.assertEqual(fields["Simplified"], "&lt;simp&gt;")
        self.assertEqual(fields["POS"], "Verb &amp; Noun")
        self.assertEqual(fields["Pinyin"], "pin &lt;yin&gt;")
        self.assertEqual(fields["Definition"], "1. one &lt;two&gt;")
        self.assertEqual(fields["DefinitionSource"], "wiktionary&amp;")
        self.assertEqual(fields["ExampleSource"], "corpus &amp; source")
        self.assertEqual(fields["ExampleFlag"], "flag&lt;1&gt;")
        self.assertEqual(fields["AltForms"], "a|b &amp; c")
        self.assertEqual(fields["Source"], "http://example.test/?a=1&amp;b=2")

    def test_rebuild_field_rendering_preserves_definition_override(self) -> None:
        fields = render_rebuilt_fields(
            primary="word",
            secondary="word",
            part_of_speech_label="Noun",
            part_of_speech_key="noun",
            pronunciation="word",
            word_audio_field="",
            sentence_audio_field="",
            example_html="",
            example_translation="",
            example_source="",
            example_flag="",
            definitions=("new definition",),
            definition_source="llm",
            definition_flag="LLM-generated",
            definition_html_override="<b>old definition</b>",
            image_field="",
            image_front_field="",
            usage_notes="",
            alt_forms_field="",
            source="",
            language_pack=chinese_language_pack(),
            template=ChineseVocabTemplate(),
        )

        self.assertEqual(fields["Definition"], "<b>old definition</b>")
        self.assertEqual(fields["DefinitionSource"], "llm")
        self.assertEqual(fields["DefinitionFlag"], "LLM-generated")

    def test_rebuild_field_rendering_accepts_supplied_template(self) -> None:
        class SourceTemplate(ChineseVocabTemplate):
            def render_candidate_fields(self, data):
                fields = super().render_candidate_fields(data)
                fields["Source"] = "custom-template"
                return fields

        fields = render_rebuilt_fields(
            primary="word",
            secondary="word",
            part_of_speech_label="Noun",
            part_of_speech_key="noun",
            pronunciation="word",
            word_audio_field="",
            sentence_audio_field="",
            example_html="",
            example_translation="",
            example_source="",
            example_flag="",
            definitions=("definition",),
            definition_source="llm",
            definition_flag="",
            definition_html_override=None,
            image_field="",
            image_front_field="",
            usage_notes="",
            alt_forms_field="",
            source="original",
            language_pack=chinese_language_pack(),
            template=SourceTemplate(),
        )

        self.assertEqual(fields["Source"], "custom-template")

    def test_rebuild_preserves_existing_definition_when_new_source_is_cedict(
        self,
    ) -> None:
        template = ChineseVocabTemplate()
        fields = {
            "Definition": "1. to break or disturb an enemy character's defence",
            "DefinitionSource": "wiktionary",
        }

        self.assertTrue(should_preserve_existing_definition(fields, "cedict", template))

    def test_rebuild_allows_wiktionary_definition_to_replace_existing_definition(
        self,
    ) -> None:
        template = ChineseVocabTemplate()
        fields = {
            "Definition": "older fallback definition",
            "DefinitionSource": "cedict",
        }

        self.assertFalse(
            should_preserve_existing_definition(fields, "wiktionary", template)
        )

    def test_rebuild_requires_template_opt_in(self) -> None:
        template = CardTemplate(
            template_id="no-rebuild",
            required_fields=("Expression",),
            note_key_field="Key",
            lookup_fields=("Expression",),
            edit_state_fields=EditStateFieldMap(primary="Expression"),
            edit_actions=(
                TemplateEditAction(
                    EDIT_ACTION_REBUILD_CARD, "Rebuild Card", ("Expression",)
                ),
            ),
        )
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={"Expression": "word"},
            template_id=template.template_id,
        )

        with self.assertRaisesRegex(ValueError, "does not support rebuild"):
            rebuild_note_fields(
                state,
                runtime=_editing_services(card_template=template).rebuild,
            )

    def test_rebuild_preserves_strict_sense_note_key_and_definition_fields(
        self,
    ) -> None:
        class StrictRebuildLanguagePack(FakeLanguagePack):
            def script_forms(
                self, term: str, entry_rows: list[dict], matched_term: str = ""
            ):
                return DictionaryForms(TRAD_WUSHI, SIMP_WUSHI)

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=("fallback definition",),
                    pronunciation="new-pin",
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
                        part_of_speech_key="verb",
                        part_of_speech_label="Verb",
                        definitions=("new full dictionary definition", "other sense"),
                        example_text="",
                        pronunciation="new-pin",
                        source_url="",
                        entries=(),
                    )
                ]

            def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
                return pronunciation

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

            def character_breakdown(self, primary: str, secondary: str) -> str:
                return ""

        base_key = "\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
        strict_key = base_key + "\u241fs2"
        state = NoteEditState(
            note_id=1,
            note_key=strict_key,
            revision="test-revision",
            fields={
                "NoteKey": strict_key,
                "Traditional": TRAD_WUSHI,
                "Simplified": SIMP_WUSHI,
                "POS": "Verb",
                "Pinyin": "old-pin",
                "Definition": "current single-sense definition",
                "DefinitionSource": "reviewed-source",
                "DefinitionFlag": "Reviewed",
                "ExampleFrag": f"{TRAD_WUSHI} example",
                "ExampleFlag": "UNPC",
                "ExampleSource": "corpus",
                "Audio": "",
                "SentenceAudio": "",
                "AltForms": "",
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        fields, word_path, sentence_path, alt_patches = rebuild_note_fields(
            state,
            runtime=_editing_services(
                language_pack=StrictRebuildLanguagePack()
            ).rebuild,
        )

        self.assertIsNone(word_path)
        self.assertIsNone(sentence_path)
        self.assertEqual(alt_patches, ())
        self.assertEqual(fields["NoteKey"], strict_key)
        self.assertEqual(fields["Definition"], "current single-sense definition")
        self.assertEqual(fields["DefinitionSource"], "reviewed-source")
        self.assertEqual(fields["DefinitionFlag"], "Reviewed")

    def test_rebuild_prepares_generated_audio_with_language_pack(self) -> None:
        class AudioPrepLanguagePack(FakeLanguagePack):
            def __init__(self) -> None:
                self.word_inputs: list[tuple[str, str, str]] = []
                self.sentence_inputs: list[tuple[str, str, str, str]] = []

            def script_forms(
                self, term: str, entry_rows: list[dict], matched_term: str = ""
            ):
                return DictionaryForms("trad", "simp")

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=("fallback",),
                    pronunciation="fallback-pin",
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
                        part_of_speech_key="verb",
                        part_of_speech_label="Verb",
                        definitions=("definition",),
                        example_text="",
                        pronunciation="raw-pin",
                        source_url="",
                        entries=(),
                    )
                ]

            def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
                return "normalized-pin"

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

            def character_breakdown(self, primary: str, secondary: str) -> str:
                return ""

            def generated_word_audio_input(
                self,
                primary: str,
                term: str,
                pronunciation: str,
            ) -> GeneratedWordAudioInput:
                self.word_inputs.append((primary, term, pronunciation))
                return GeneratedWordAudioInput(
                    term_text="prepared-word",
                    pronunciation_hint="prepared-word-pron",
                )

            def generated_sentence_audio_input(
                self,
                example_html: str,
                primary: str,
                term: str,
                pronunciation: str,
            ) -> GeneratedSentenceAudioInput:
                self.sentence_inputs.append(
                    (example_html, primary, term, pronunciation)
                )
                return GeneratedSentenceAudioInput(
                    sentence_text="prepared-sentence",
                    term_text="prepared-sentence-term",
                    pronunciation_hint="prepared-sentence-pron",
                )

        class RuntimeWithAudioCapture(_RuntimeTemplateMixin):
            card_template = ChineseVocabTemplate()

            def __init__(self, language_pack: AudioPrepLanguagePack) -> None:
                self.language_pack = language_pack
                self.media_dir = TEST_MEDIA_DIR
                self.word_calls: list[dict] = []
                self.sentence_calls: list[dict] = []

            def synthesize_word_audio(self, *args, **kwargs):
                self.word_calls.append({"args": args, "kwargs": kwargs})
                return "[sound:word.mp3]", None

            def synthesize_sentence_audio(self, *args, **kwargs):
                self.sentence_calls.append({"args": args, "kwargs": kwargs})
                return "[sound:sentence.mp3]", None

        language_pack = AudioPrepLanguagePack()
        runtime = RuntimeWithAudioCapture(language_pack)
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={
                "NoteKey": "key",
                "Traditional": "word",
                "Simplified": "simp",
                "POS": "Verb",
                "Pinyin": "old-pin",
                "Definition": "",
                "DefinitionFlag": "",
                "DefinitionSource": "",
                "ExampleFrag": "<b>trad</b> sentence",
                "ExampleFlag": "",
                "ExampleSource": "",
                "Audio": "",
                "SentenceAudio": "",
                "AltForms": "",
            },
            template_id=ChineseVocabTemplate().template_id,
        )

        fields, word_path, sentence_path, alt_patches = rebuild_note_fields(
            state,
            runtime=runtime,
        )

        self.assertIsNone(word_path)
        self.assertIsNone(sentence_path)
        self.assertEqual(alt_patches, ())
        self.assertEqual(fields["Audio"], "[sound:word.mp3]")
        self.assertEqual(fields["SentenceAudio"], "[sound:sentence.mp3]")
        self.assertEqual(language_pack.word_inputs, [("trad", "word", "raw-pin")])
        self.assertEqual(
            language_pack.sentence_inputs[0][1:], ("trad", "word", "raw-pin")
        )
        self.assertEqual(runtime.word_calls[0]["args"], ())
        self.assertEqual(
            runtime.word_calls[0]["kwargs"],
            {
                "term": "prepared-word",
                "pronunciation": "prepared-word-pron",
                "output_dir": str(runtime.media_dir),
                "force_refresh": True,
            },
        )
        self.assertEqual(runtime.sentence_calls[0]["args"], ())
        self.assertEqual(
            runtime.sentence_calls[0]["kwargs"],
            {
                "sentence": "prepared-sentence",
                "term": "prepared-sentence-term",
                "pronunciation": "prepared-sentence-pron",
                "output_dir": str(runtime.media_dir / "sentences"),
                "force_refresh": True,
            },
        )

    def test_rebuild_uses_card_template_render_contract(self) -> None:
        class GenericRebuildTemplate(CardTemplate):
            def __init__(self) -> None:
                super().__init__(
                    template_id="generic-rebuild",
                    required_fields=("Key", "Expression", "Meaning"),
                    note_key_field="Key",
                    lookup_fields=("Expression",),
                    edit_state_fields=EditStateFieldMap(
                        primary="Expression",
                        secondary="Reading",
                        part_of_speech="PartOfSpeech",
                        pronunciation="Pronunciation",
                    ),
                    definition_field="Meaning",
                    definition_flag_field="MeaningFlag",
                    definition_source_field="MeaningSource",
                    example_field="SentenceText",
                    example_flag_field="SentenceFlag",
                    example_source_field="SentenceSource",
                    word_audio_field="WordSound",
                    sentence_audio_field="SentenceSound",
                    alt_forms_field="Variants",
                    image_fields=(("Back", "BackArt"), ("Front", "FrontArt")),
                    pronunciation_label="Pronunciation",
                    edit_actions=(
                        TemplateEditAction(
                            EDIT_ACTION_REBUILD_CARD, "Rebuild Card", ("Expression",)
                        ),
                    ),
                    rebuild_enabled=True,
                )

            def render_candidate_fields(self, data):
                return {
                    "Key": f"{data.primary}:{data.part_of_speech_key}:{data.pronunciation}",
                    "Expression": data.primary,
                    "Reading": data.secondary,
                    "PartOfSpeech": data.part_of_speech_label,
                    "Pronunciation": data.pronunciation,
                    "WordSound": data.word_audio_field,
                    "SentenceSound": data.sentence_audio_field,
                    "SentenceText": data.example_html,
                    "SentenceFlag": data.example_flag,
                    "SentenceSource": data.example_source,
                    "Meaning": " | ".join(data.definitions),
                    "MeaningFlag": data.definition_flag,
                    "MeaningSource": data.definition_source,
                    "BackArt": data.image_field,
                    "FrontArt": data.image_front_field,
                    "Variants": data.alt_forms,
                    "Notes": data.notes,
                    "SourceUrl": data.source,
                }

        class RebuildLanguagePack(FakeLanguagePack):
            def script_forms(
                self, term: str, entry_rows: list[dict], matched_term: str = ""
            ):
                return DictionaryForms("trad", "reading")

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=(),
                    pronunciation="pin1",
                    part_of_speech_label=part_of_speech_label,
                )

            def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
                return "pin-normalized"

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return ["variant"]

            def character_breakdown(self, primary: str, secondary: str) -> str:
                return "chars"

        class RuntimeWithTemplate(_RuntimeTemplateMixin):
            language_pack = RebuildLanguagePack()
            media_dir = TEST_MEDIA_DIR

            def synthesize_word_audio(self, *args, **kwargs):
                return "[sound:word.mp3]", None

            def strip_html_for_tts(self, text: str) -> str:
                return "plain sentence"

            def synthesize_sentence_audio(self, *args, **kwargs):
                return "[sound:sentence.mp3]", None

        template = GenericRebuildTemplate()
        RuntimeWithTemplate.card_template = template
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={
                "Key": "key",
                "Expression": "word",
                "Reading": "old-reading",
                "PartOfSpeech": "",
                "Pronunciation": "old-pin",
                "Meaning": "<b>old definition</b>",
                "MeaningFlag": "manual",
                "MeaningSource": "manual",
                "SentenceText": "<b>trad</b> sentence",
                "SentenceFlag": "custom flag",
                "SentenceSource": "custom source",
                "WordSound": "[sound:old-word.mp3]",
                "SentenceSound": "[sound:old-sentence.mp3]",
                "Variants": "old-form",
                "BackArt": '<img src="back.png">',
                "FrontArt": '<img src="front.png">',
            },
            template_id=template.template_id,
        )

        fields, word_path, sentence_path, alt_patches = rebuild_note_fields(
            state,
            runtime=RuntimeWithTemplate(),
        )

        self.assertIsNone(word_path)
        self.assertIsNone(sentence_path)
        self.assertEqual(alt_patches, ())
        self.assertEqual(fields["Expression"], "trad")
        self.assertEqual(fields["Reading"], "reading")
        self.assertEqual(fields["Pronunciation"], "pin-normalized")
        self.assertEqual(fields["Meaning"], "<b>old definition</b>")
        self.assertEqual(fields["MeaningFlag"], "manual")
        self.assertEqual(fields["MeaningSource"], "manual")
        self.assertEqual(fields["SentenceFlag"], "custom flag")
        self.assertEqual(fields["SentenceSource"], "custom source")
        self.assertEqual(fields["BackArt"], '<img src="back.png">')
        self.assertEqual(fields["FrontArt"], '<img src="front.png">')
        self.assertEqual(fields["WordSound"], "[sound:word.mp3]")
        self.assertEqual(fields["SentenceSound"], "[sound:sentence.mp3]")
        self.assertIn("old-form", fields["Variants"])
        self.assertIn("variant", fields["Variants"])
        self.assertNotIn("Traditional", fields)
        self.assertNotIn("Definition", fields)
        self.assertNotIn("ExampleFrag", fields)

    def test_rebuild_uses_state_template_for_field_metadata(self) -> None:
        class RenamedChineseTemplate(ChineseVocabTemplate):
            def __init__(self) -> None:
                super().__init__()
                object.__setattr__(self, "definition_field", "Meaning")
                object.__setattr__(self, "definition_flag_field", "MeaningFlag")
                object.__setattr__(self, "definition_source_field", "MeaningSource")
                object.__setattr__(self, "example_field", "SentenceText")
                object.__setattr__(self, "example_flag_field", "SentenceFlag")
                object.__setattr__(self, "example_source_field", "SentenceSource")
                object.__setattr__(self, "word_audio_field", "WordSound")
                object.__setattr__(self, "sentence_audio_field", "SentenceSound")
                object.__setattr__(self, "alt_forms_field", "Variants")
                object.__setattr__(
                    self,
                    "image_fields",
                    (("Back", "BackArt"), ("Front", "FrontArt")),
                )

            def render_candidate_fields(self, data):
                fields = super().render_candidate_fields(data)
                for old_field, new_field in {
                    "Definition": "Meaning",
                    "DefinitionFlag": "MeaningFlag",
                    "DefinitionSource": "MeaningSource",
                    "ExampleFrag": "SentenceText",
                    "ExampleFlag": "SentenceFlag",
                    "ExampleSource": "SentenceSource",
                    "Audio": "WordSound",
                    "SentenceAudio": "SentenceSound",
                    "AltForms": "Variants",
                    "Image": "BackArt",
                    "ImageFront": "FrontArt",
                }.items():
                    fields[new_field] = fields.pop(old_field)
                return fields

        class RebuildLanguagePack(FakeLanguagePack):
            def script_forms(
                self, term: str, entry_rows: list[dict], matched_term: str = ""
            ):
                return DictionaryForms("trad", "simp")

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=(),
                    pronunciation="pin1",
                    part_of_speech_label=part_of_speech_label,
                )

            def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
                return "pin-normalized"

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return ["variant"]

            def character_breakdown(self, primary: str, secondary: str) -> str:
                return "chars"

        class RuntimeWithTemplate(_RuntimeTemplateMixin):
            language_pack = RebuildLanguagePack()
            media_dir = TEST_MEDIA_DIR

            def synthesize_word_audio(self, *args, **kwargs):
                return "[sound:word.mp3]", None

            def strip_html_for_tts(self, text: str) -> str:
                return "plain sentence"

            def synthesize_sentence_audio(self, *args, **kwargs):
                return "[sound:sentence.mp3]", None

        template = RenamedChineseTemplate()
        RuntimeWithTemplate.card_template = template
        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={
                "Traditional": "trad",
                "Simplified": "simp",
                "POS": "",
                "Pinyin": "old-pin",
                "Meaning": "<b>old definition</b>",
                "MeaningFlag": "manual",
                "MeaningSource": "wiktionary",
                "SentenceText": "<b>trad</b> sentence",
                "SentenceFlag": "custom flag",
                "SentenceSource": "custom source",
                "WordSound": "[sound:old-word.mp3]",
                "SentenceSound": "[sound:old-sentence.mp3]",
                "Variants": "old-form",
                "BackArt": '<img src="back.png">',
                "FrontArt": '<img src="front.png">',
            },
            template_id=template.template_id,
        )

        fields, word_path, sentence_path, alt_patches = rebuild_note_fields(
            state,
            runtime=RuntimeWithTemplate(),
        )

        self.assertIsNone(word_path)
        self.assertIsNone(sentence_path)
        self.assertEqual(alt_patches, ())
        self.assertEqual(fields["Meaning"], "<b>old definition</b>")
        self.assertEqual(fields["MeaningFlag"], "manual")
        self.assertEqual(fields["MeaningSource"], "wiktionary")
        self.assertEqual(fields["SentenceFlag"], "custom flag")
        self.assertEqual(fields["SentenceSource"], "custom source")
        self.assertEqual(fields["BackArt"], '<img src="back.png">')
        self.assertEqual(fields["FrontArt"], '<img src="front.png">')
        self.assertEqual(fields["WordSound"], "[sound:word.mp3]")
        self.assertEqual(fields["SentenceSound"], "[sound:sentence.mp3]")
        self.assertIn("old-form", fields["Variants"])
        self.assertIn("variant", fields["Variants"])
        self.assertNotIn("Definition", fields)
        self.assertNotIn("ExampleFrag", fields)
        self.assertNotIn("Image", fields)

    def test_rebuild_returns_generic_alt_form_patches(self) -> None:
        class RebuildLanguagePack(FakeLanguagePack):
            def script_forms(
                self, term: str, entry_rows: list[dict], matched_term: str = ""
            ):
                return DictionaryForms("trad", "simp")

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=(),
                    pronunciation="pin1",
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
                        part_of_speech_key="noun",
                        part_of_speech_label="Noun",
                        definitions=("alternative form of canonical",),
                        example_text="",
                        pronunciation="altpin",
                        source_url="",
                        entries=(),
                    ),
                    DictionaryBundle(
                        part_of_speech_key="noun",
                        part_of_speech_label="Noun",
                        definitions=("real definition",),
                        example_text="",
                        pronunciation="pin1",
                        source_url="",
                        entries=(),
                    ),
                ]

            def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
                return "pin-normalized"

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

            def character_breakdown(self, primary: str, secondary: str) -> str:
                return "chars"

        class RuntimeWithAltBundle(_RuntimeTemplateMixin):
            card_template = ChineseVocabTemplate()
            language_pack = RebuildLanguagePack()
            media_dir = TEST_MEDIA_DIR

            def synthesize_word_audio(self, *args, **kwargs):
                return "[sound:word.mp3]", None

            def strip_html_for_tts(self, text: str) -> str:
                return "plain sentence"

            def synthesize_sentence_audio(self, *args, **kwargs):
                return "[sound:sentence.mp3]", None

        state = NoteEditState(
            note_id=1,
            note_key="key",
            revision="test-revision",
            fields={
                "NoteKey": "key",
                "Traditional": "term",
                "Simplified": "simp",
                "POS": "Noun",
                "Pinyin": "old-pin",
                "Definition": "",
                "DefinitionFlag": "",
                "DefinitionSource": "",
                "ExampleFrag": "",
                "ExampleFlag": "",
                "ExampleSource": "",
                "AltForms": "",
            },
            template_id=ChineseVocabTemplate().template_id,
        )
        fields, word_path, sentence_path, alt_patches = rebuild_note_fields(
            state,
            runtime=RuntimeWithAltBundle(),
        )

        self.assertIsNone(word_path)
        self.assertIsNone(sentence_path)
        self.assertEqual(fields["Traditional"], "trad")
        self.assertEqual(alt_patches[0].term, "term")
        self.assertEqual(alt_patches[0].canonical_candidates, ("canonical",))


class DiscordEditWorkflowCallbackTests(unittest.IsolatedAsyncioTestCase):
    """Drive Discord edit workflow callbacks through fake interactions."""

    async def test_send_rebuild_preview_prompts_for_unsplit_multi_sense_split(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            presenter = DiscordMessagePresenter()
            interaction = FakeDiscordInteraction(user_id=123)
            state = _sample_state(
                note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
            )
            session_id, sessions = _store_edit_session(state)

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await send_rebuild_preview(
                    interaction,
                    TRAD_WUSHI,
                    session_id,
                    sessions=sessions,
                    rebuild_sessions=RebuildSessionService(sessions.store),
                    callback_scope=_runtime_provider(runtime, sessions),
                    presenter=presenter,
                    view_factory=EditCardView,
                )

            self.assertEqual(runtime.rebuild_creation_calls, [])
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                f"Rebuild can split {TRAD_WUSHI} into multiple senses.",
            )
            self.assertIsInstance(
                interaction.followup.sent[-1]["view"], RebuildSplitPromptView
            )
            interaction.followup.sent[-1]["view"].stop()

    async def test_rebuild_split_selection_requires_schedule_choice_for_studied_cards(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(
                Path(temp_dir) / "media",
                schedule_summary=CardScheduleSummary(
                    note_id=1,
                    card_ids=(201,),
                    studied=True,
                    total_reps=8,
                    max_interval=21,
                ),
            )
            session_id, sessions = _store_rebuild_session(
                _sample_state(
                    note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
                ),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1", "b0:s2"),
            )
            view = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
            ).sense_selection_view()
            interaction = FakeDiscordInteraction(user_id=123)

            self.assertFalse(
                any(hasattr(child, "parent_view") for child in view.children)
            )
            await _item_with_label(view, "Continue").callback(interaction)

            self.assertEqual(
                interaction.response.edits[-1]["content"],
                "Choose which selected sense keeps the existing Anki schedule.",
            )
            schedule_view = interaction.response.edits[-1]["view"]
            self.assertIsInstance(schedule_view, RebuildScheduleSelectionView)
            self.assertFalse(
                any(hasattr(child, "parent_view") for child in schedule_view.children)
            )

    async def test_rebuild_split_examples_include_current_example_for_preserved_sense(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_rebuild_session(
                _sample_state(
                    note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
                ),
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s1", "b0:s2"),
            )
            view = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
            ).sense_selection_view()
            interaction = FakeDiscordInteraction(user_id=123)

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.examples.asyncio.to_thread",
                _immediate_to_thread,
            ):
                await _item_with_label(view, "Continue").callback(interaction)

            next_view = interaction.message.edits[-1]["view"]
            self.assertIsInstance(next_view, RebuildSplitExampleSelectionView)
            self.assertFalse(
                any(hasattr(child, "parent_view") for child in next_view.children)
            )
            self.assertEqual(runtime.split_lookup_calls, [("b0:s1", "b0:s2")])
            self.assertEqual(next_view.rebuild_selection.preserve_option_id, "b0:s1")
            self.assertEqual(
                next_view.rebuild_selection.examples_by_option["b0:s1"][0].text,
                "old example",
            )
            self.assertEqual(
                next_view.rebuild_selection.examples_by_option["b0:s1"][0].option_id,
                "b0:s1:current",
            )

    async def test_rebuild_split_finalize_migrates_selected_only_and_refreshes_edit_card(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            edit_message = FakeDiscordMessage()
            state = _sample_state(
                note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
            )
            old_word = runtime.media_dir / "old-word.mp3"
            old_sentence = runtime.media_dir / "sentences" / "old-sentence.mp3"
            old_word.write_text("old", encoding="utf-8")
            old_sentence.write_text("old", encoding="utf-8")
            selected = {
                "b0:s2": SelectiveExampleCandidate(
                    "b0:s2:c0",
                    "sense two example",
                    "",
                    "General",
                    "general",
                    "corpus",
                    "GEN",
                )
            }
            session_id, sessions = _store_rebuild_session(
                state,
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s2",),
                examples_by_option={"b0:s2": (selected["b0:s2"],)},
                selected_examples=selected,
                preserve_option_id="b0:s2",
            )
            view = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
                edit_message=edit_message,
            ).example_selection_view()
            interaction = FakeDiscordInteraction(user_id=123)

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.examples.asyncio.to_thread",
                _immediate_to_thread,
            ):
                await partial(view.save_selection, button=view.finalize)(interaction)

            self.assertEqual(runtime.migrate_calls[0]["preserve_option_id"], "b0:s2")
            self.assertEqual(
                set(runtime.migrate_calls[0]["selected_examples"]), {"b0:s2"}
            )
            self.assertEqual(runtime.replaced_audio_calls[0]["state"], state)
            self.assertFalse(old_word.exists())
            self.assertFalse(old_sentence.exists())
            self.assertEqual(
                state.note_key, runtime.split_preview.option_by_id("b0:s2").note_key
            )
            self.assertEqual(
                interaction.message.edits[-1]["content"],
                "Split rebuild finished. Summary posted below.",
            )
            self.assertEqual(
                edit_message.edits[-1]["content"], f"Edit card: {TRAD_WUSHI}"
            )
            edit_message.edits[-1]["view"].stop()

    async def test_rebuild_split_finalize_passes_definition_overrides_to_migration(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            edit_message = FakeDiscordMessage()
            state = _sample_state(
                note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
            )
            selected = {
                "b0:s2": SelectiveExampleCandidate(
                    "b0:s2:c0",
                    "sense two example",
                    "",
                    "General",
                    "general",
                    "corpus",
                    "GEN",
                )
            }
            override = DefinitionOverride("manual split definition", source="")
            session_id, sessions = _store_rebuild_session(
                state,
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s2",),
                examples_by_option={"b0:s2": (selected["b0:s2"],)},
                selected_examples=selected,
                definition_overrides={"b0:s2": override},
                preserve_option_id="b0:s2",
            )
            view = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
                edit_message=edit_message,
            ).example_selection_view()
            interaction = FakeDiscordInteraction(user_id=123)

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_split.examples.asyncio.to_thread",
                _immediate_to_thread,
            ):
                await partial(view.save_selection, button=view.finalize)(interaction)

            overrides = runtime.migrate_calls[0]["definition_overrides"]
            self.assertEqual(overrides["b0:s2"].definition, "manual split definition")
            self.assertEqual(overrides["b0:s2"].source, "custom")

    async def test_rebuild_split_custom_definition_modal_updates_current_option(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeRebuildSplitRuntime(Path(temp_dir) / "media")
            state = _sample_state(
                note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi"
            )
            selected = {
                "b0:s2": SelectiveExampleCandidate(
                    "b0:s2:c0",
                    "sense two example",
                    "",
                    "General",
                    "general",
                    "corpus",
                    "GEN",
                )
            }
            session_id, sessions = _store_rebuild_session(
                state,
                preview=runtime.split_preview,
                schedule_summary=runtime.schedule_summary,
                selected_option_ids=("b0:s2",),
                examples_by_option={"b0:s2": (selected["b0:s2"],)},
                selected_examples=selected,
                preserve_option_id="b0:s2",
            )
            view = _rebuild_split_navigator(
                session_id,
                sessions,
                runtime,
            ).example_selection_view()
            modal_interaction = FakeDiscordInteraction(user_id=123)

            await _item_with_label(view, "Custom Definition").callback(
                modal_interaction
            )

            modal = modal_interaction.response.modals[0]
            self.assertIsInstance(modal, RebuildCustomDefinitionModal)
            self.assertEqual(modal.source_input.default, "custom")

            _text_input_set_value(modal.definition_input, "manual rebuild definition")
            _text_input_set_value(modal.source_input, "")
            submit_interaction = FakeDiscordInteraction(user_id=123)
            await modal.on_submit(submit_interaction)

            refreshed = submit_interaction.response.edits[-1]["view"]
            self.assertIsInstance(refreshed, RebuildSplitExampleSelectionView)
            self.assertEqual(
                refreshed.rebuild_selection.definition_override_map["b0:s2"].definition,
                "manual rebuild definition",
            )
            self.assertEqual(
                refreshed.rebuild_selection.definition_override_map["b0:s2"].source,
                "custom",
            )

    async def test_edit_card_custom_definition_button_sends_definition_preview(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            view = EditCardView(
                session_id,
                sessions,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )
            modal_interaction = FakeDiscordInteraction(user_id=123)

            await _item_with_label(view, "Custom Definition").callback(
                modal_interaction
            )

            modal = modal_interaction.response.modals[0]
            self.assertIsInstance(modal, EditDefinitionModal)
            self.assertEqual(modal.source_input.default, "custom")
            self.assertEqual(modal.definition_input.default, "old definition")

            _text_input_set_value(modal.definition_input, "manual edited definition")
            _text_input_set_value(modal.source_input, "")
            submit_interaction = FakeDiscordInteraction(user_id=123)
            await modal.on_submit(submit_interaction)

            message = submit_interaction.response.sent_messages[0]
            self.assertEqual(message["content"], "Review definition update.")
            self.assertIsInstance(message["view"], DefinitionUpdatePreviewView)
            self.assertEqual(
                message["view"].override.definition, "manual edited definition"
            )
            self.assertEqual(message["view"].override.source, "custom")

    async def test_edit_card_lookup_definition_button_sends_llm_definition_preview(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            runtime.lookup_definition_result = DefinitionLookupResult(
                status="ok",
                decision="accept",
                definition_en="looked up definition",
                definition_source="llm_synthesis:zhwiki",
            )
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            view = EditCardView(
                session_id,
                sessions,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )
            interaction = FakeDiscordInteraction(user_id=123)

            with patch(
                "anki_builder_app.interfaces.discord.workflows.edit_cards.asyncio.to_thread",
                _immediate_to_thread,
            ):
                await _item_with_label(view, "Lookup Definition").callback(interaction)

            self.assertEqual(runtime.lookup_definition_calls, [state])
            message = interaction.followup.sent[0]
            self.assertEqual(message["content"], "Review definition update.")
            self.assertIsInstance(message["view"], DefinitionUpdatePreviewView)
            self.assertEqual(
                message["view"].override.definition, "looked up definition"
            )
            self.assertEqual(message["view"].override.source, "llm_synthesis:zhwiki")
            self.assertEqual(
                message["view"].override.definition_flag, LLM_GENERATED_EXAMPLE_FLAG
            )

    async def test_sentence_preview_timeout_cleanup_and_update_failure_paths(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            runtime = FakeUiRuntime(media_dir)
            presenter = DiscordMessagePresenter()
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)

            sentence_timeout_path = media_dir / "sentences" / "timeout-sentence.mp3"
            sentence_timeout_path.write_text("sentence", encoding="utf-8")
            sentence_view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="sentence",
                example_html="<b>sentence</b>",
                example_source="custom",
                audio_field="[sound:timeout-sentence.mp3]",
                audio_path=sentence_timeout_path,
                original_audio_field="",
                edit_message=FakeDiscordMessage(),
                callback_scope=provider,
                presenter=presenter,
            )
            await sentence_view.on_timeout()
            self.assertFalse(sentence_timeout_path.exists())

            failed_sentence_path = media_dir / "sentences" / "failed-sentence.mp3"
            failed_sentence_path.write_text("sentence", encoding="utf-8")
            failed_sentence_view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="sentence",
                example_html="<b>sentence</b>",
                example_source="custom",
                audio_field="[sound:failed-sentence.mp3]",
                audio_path=failed_sentence_path,
                original_audio_field="",
                edit_message=FakeDiscordMessage(),
                callback_scope=provider,
                presenter=presenter,
            )
            runtime.raise_update = RuntimeError("sentence boom")
            failed_sentence_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(failed_sentence_view, "Save").callback(
                    failed_sentence_interaction
                )
            self.assertEqual(
                failed_sentence_interaction.followup.sent[0]["content"],
                "Anki update failed: The card operation could not finish. "
                "Review the current result before retrying.",
            )
            retained = SentenceAudioSessionService(sessions.store).get(
                session_id,
                failed_sentence_view.preview_revision,
            )
            self.assertFalse(retained.saving)
            self.assertTrue(failed_sentence_path.exists())
            runtime.raise_update = None
            await failed_sentence_view.on_timeout()
            self.assertFalse(failed_sentence_path.exists())

    async def test_sentence_preview_save_modal_edits_and_pronunciation_override(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            runtime = FakeUiRuntime(media_dir)
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            old_path = media_dir / "sentences" / "old-sentence.mp3"
            old_path.write_text("old", encoding="utf-8")
            new_path = media_dir / "sentences" / "new-sentence.mp3"
            new_path.write_text("new", encoding="utf-8")
            edit_message = FakeDiscordMessage()
            view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="new sentence",
                example_html="<b>new sentence</b>",
                example_source="custom",
                audio_field="[sound:new-sentence.mp3]",
                audio_path=new_path,
                original_audio_field="[sound:old-sentence.mp3]",
                edit_message=edit_message,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                example_flag="review",
            )

            edit_sentence_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Edit Sentence").callback(
                edit_sentence_interaction
            )
            self.assertIsInstance(
                edit_sentence_interaction.response.modals[0], SentenceTextModal
            )
            edit_pronunciation_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Edit Pronunciation").callback(
                edit_pronunciation_interaction
            )
            self.assertIsInstance(
                edit_pronunciation_interaction.response.modals[0],
                SentencePronunciationModal,
            )

            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(view, "Save").callback(
                    FakeDiscordInteraction(user_id=123)
                )

            self.assertEqual(
                runtime.update_calls[0]["fields"],
                {
                    "ExampleFrag": "<b>new sentence</b>",
                    "ExampleSource": "custom",
                    "ExampleFlag": "review",
                    "SentenceAudio": "[sound:new-sentence.mp3]",
                },
            )
            self.assertFalse(old_path.exists())
            self.assertEqual(state.fields["ExampleSource"], "custom")
            self.assertEqual(
                edit_message.edits[0]["content"], f"Edit card: {TRAD_WUSHI}"
            )
            self.assertIsNone(sessions.get(session_id).sentence_preview)

            draft_path = media_dir / "sentences" / "draft-sentence.mp3"
            draft_path.write_text("draft", encoding="utf-8")
            view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="draft sentence",
                example_html="<b>draft sentence</b>",
                example_source="custom",
                audio_field="[sound:draft-sentence.mp3]",
                audio_path=draft_path,
                original_audio_field="[sound:new-sentence.mp3]",
                edit_message=edit_message,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )
            preview_message = FakeDiscordMessage()
            modal = SentenceTextModal(
                view.session_id,
                view.preview_revision,
                PreviewMessage(preview_message, view.preview_revision),
                view.edit_message,
                sessions=view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    view.sessions.store
                ),
                callback_scope=view.callback_scope,
                presenter=view.presenter,
                view_factory=EditCardView,
            )
            old_preview_path = view.preview.audio_path
            _text_input_set_value(modal.sentence_input, "edited sentence")
            text_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await modal.on_submit(text_interaction)
            self.assertFalse(old_preview_path.exists())
            edited_view = preview_message.edits[-1]["view"]
            self.assertIsInstance(edited_view, SentencePreviewView)
            self.assertEqual(edited_view.preview.sentence_text, "edited sentence")
            self.assertEqual(
                runtime.audio_calls[0]["sentence"],
                f"generated:<b>edited sentence</b> for {TRAD_WUSHI}/{SIMP_WUSHI}",
            )
            self.assertEqual(runtime.audio_calls[0]["term"], TRAD_WUSHI)
            self.assertEqual(runtime.audio_calls[0]["pronunciation"], "wushi")
            self.assertIn(
                "Preview sentence audio with edited example",
                text_interaction.followup.sent[0]["content"],
            )
            self.assertNotIn("content", preview_message.edits[0])
            self.assertNotIn("attachments", preview_message.edits[0])
            self.assertIsInstance(
                preview_message.edits[0]["view"], SentenceAudioLoadingView
            )
            self.assertEqual(
                preview_message.edits[-1]["content"],
                "Preview sentence audio:\n> edited sentence\nSource: `custom`",
            )
            self.assertIsInstance(
                preview_message.edits[-1]["view"], SentencePreviewView
            )

            runtime.sentence_audio_returns_none = True
            no_output_modal = SentenceTextModal(
                edited_view.session_id,
                edited_view.preview_revision,
                PreviewMessage(preview_message, edited_view.preview_revision),
                edited_view.edit_message,
                sessions=edited_view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    edited_view.sessions.store
                ),
                callback_scope=edited_view.callback_scope,
                presenter=edited_view.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(no_output_modal.sentence_input, "no output sentence")
            no_output_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await no_output_modal.on_submit(no_output_interaction)
            self.assertEqual(
                no_output_interaction.followup.sent[0]["content"],
                "Synthesis produced no output.",
            )
            self.assertEqual(edited_view.preview.sentence_text, "edited sentence")
            runtime.sentence_audio_returns_none = False

            empty_modal = SentenceTextModal(
                edited_view.session_id,
                edited_view.preview_revision,
                PreviewMessage(preview_message, edited_view.preview_revision),
                edited_view.edit_message,
                sessions=edited_view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    edited_view.sessions.store
                ),
                callback_scope=edited_view.callback_scope,
                presenter=edited_view.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(empty_modal.sentence_input, "   ")
            empty_interaction = FakeDiscordInteraction(user_id=123)
            await empty_modal.on_submit(empty_interaction)
            self.assertEqual(
                empty_interaction.followup.sent[0]["content"],
                "Example cannot be empty.",
            )

            pronunciation_modal = SentencePronunciationModal(
                edited_view.session_id,
                edited_view.preview_revision,
                PreviewMessage(preview_message, edited_view.preview_revision),
                edited_view.edit_message,
                sessions=edited_view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    edited_view.sessions.store
                ),
                callback_scope=edited_view.callback_scope,
                presenter=edited_view.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(pronunciation_modal.pronunciation_input, "empty")
            empty_pronunciation = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await pronunciation_modal.on_submit(empty_pronunciation)
            self.assertIn(
                "Pronunciation input must contain",
                empty_pronunciation.followup.sent[0]["content"],
            )

            _text_input_set_value(pronunciation_modal.pronunciation_input, "pin1")
            valid_pronunciation = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await pronunciation_modal.on_submit(valid_pronunciation)
            pronunciation_view = preview_message.edits[-1]["view"]
            self.assertEqual(pronunciation_view.preview.pronunciation_text, "pin1")
            self.assertIn(
                "Pronunciation override: `pin1`",
                preview_message.edits[-1]["content"],
            )
            self.assertIn(
                "Preview sentence audio with pronunciation override",
                valid_pronunciation.followup.sent[0]["content"],
            )

    async def test_sentence_preview_discard_and_modal_edit_failure_branches(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            runtime = FakeUiRuntime(media_dir)
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            sentence_path = media_dir / "sentences" / "discard-sentence.mp3"
            sentence_path.write_text("sentence", encoding="utf-8")
            view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="sentence",
                example_html="<b>sentence</b>",
                example_source="custom",
                audio_field="[sound:discard-sentence.mp3]",
                audio_path=sentence_path,
                original_audio_field="",
                edit_message=FakeDiscordMessage(),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )

            wrong_user = FakeDiscordInteraction(user_id=999)
            await _item_with_label(view, "Discard").callback(wrong_user)
            self.assertEqual(
                wrong_user.response.sent_messages[0]["content"], "Not your session."
            )
            self.assertTrue(sentence_path.exists())

            right_user = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Discard").callback(right_user)
            self.assertFalse(sentence_path.exists())
            self.assertEqual(view.preview_message.message.edits[-1]["content"], "Discarded.")

            replacement_path = media_dir / "sentences" / "replacement-sentence.mp3"
            replacement_path.write_text("replacement", encoding="utf-8")
            view = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="replacement sentence",
                example_html="<b>replacement sentence</b>",
                example_source="custom",
                audio_field="[sound:replacement-sentence.mp3]",
                audio_path=replacement_path,
                original_audio_field="",
                edit_message=FakeDiscordMessage(),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )
            raising_preview_message = FakeDiscordMessage(
                raise_edit=RuntimeError("edit failed")
            )
            modal = SentenceTextModal(
                view.session_id,
                view.preview_revision,
                PreviewMessage(raising_preview_message, view.preview_revision),
                view.edit_message,
                sessions=view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    view.sessions.store
                ),
                callback_scope=view.callback_scope,
                presenter=view.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(modal.sentence_input, "still sends preview")
            interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await modal.on_submit(interaction)
            self.assertEqual(
                interaction.followup.sent[0]["content"],
                "Preview sentence audio with edited example:",
            )
            self.assertIsInstance(
                interaction.followup.sent[0]["view"],
                SentencePreviewView,
            )

            for label in ("Save", "Edit Sentence", "Edit Pronunciation", "Discard"):
                stale_interaction = FakeDiscordInteraction(user_id=123)
                await _item_with_label(view, label).callback(stale_interaction)
                messages = (
                    stale_interaction.followup.sent
                    or stale_interaction.response.sent_messages
                )
                if label == "Discard":
                    self.assertEqual(messages, [])
                else:
                    self.assertEqual(messages[0]["content"], "This sentence preview is no longer current.")
                    self.assertTrue(messages[0]["ephemeral"])

            current = sessions.get(session_id).sentence_preview
            self.assertIsNotNone(current)
            current_view = SentencePreviewView(
                session_id,
                current.revision,
                view.edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
                preview_message=PreviewMessage(FakeDiscordMessage(), current.revision),
    )
            pronunciation_modal = SentencePronunciationModal(
                current_view.session_id,
                current_view.preview_revision,
                PreviewMessage(raising_preview_message, current_view.preview_revision),
                current_view.edit_message,
                sessions=current_view.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    current_view.sessions.store
                ),
                callback_scope=current_view.callback_scope,
                presenter=current_view.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(pronunciation_modal.pronunciation_input, "pin2")
            pronunciation_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await pronunciation_modal.on_submit(pronunciation_interaction)
            self.assertEqual(
                pronunciation_interaction.followup.sent[0]["content"],
                "Preview sentence audio with pronunciation override:",
            )
            self.assertIsInstance(
                pronunciation_interaction.followup.sent[0]["view"],
                SentencePreviewView,
            )

    async def test_sentence_modal_synthesis_error_and_no_output_branches(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            edit_message = FakeDiscordMessage()

            custom_modal = CustomExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(custom_modal.sentence_input, "custom")
            _text_input_set_value(custom_modal.source_input, "manual")
            runtime.raise_sentence_audio = RuntimeError("sentence failed")
            custom_failed = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await custom_modal.on_submit(custom_failed)
            self.assertEqual(
                custom_failed.followup.sent[0]["content"],
                "Synthesis failed: sentence failed",
            )

            current_modal = EditCurrentExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(current_modal.sentence_input, "current")
            current_failed = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await current_modal.on_submit(current_failed)
            self.assertEqual(
                current_failed.followup.sent[0]["content"],
                "Synthesis failed: sentence failed",
            )

            runtime.raise_sentence_audio = None
            runtime.sentence_audio_returns_none = True
            custom_none = CustomExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(custom_none.sentence_input, "custom no output")
            _text_input_set_value(custom_none.source_input, "manual")
            custom_no_output = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await custom_none.on_submit(custom_no_output)
            self.assertEqual(
                custom_no_output.followup.sent[0]["content"],
                "Synthesis produced no output.",
            )
            self.assertIsNone(custom_no_output.followup.sent[0]["view"])

            current_none = EditCurrentExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(current_none.sentence_input, "current no output")
            current_no_output = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await current_none.on_submit(current_no_output)
            self.assertEqual(
                current_no_output.followup.sent[0]["content"],
                "Synthesis produced no output.",
            )
            self.assertIsNone(current_no_output.followup.sent[0]["view"])
            runtime.sentence_audio_returns_none = False

            empty_current = EditCurrentExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(empty_current.sentence_input, " ")
            empty_current_interaction = FakeDiscordInteraction(user_id=123)
            await empty_current.on_submit(empty_current_interaction)
            self.assertEqual(
                empty_current_interaction.followup.sent[0]["content"],
                "Example cannot be empty.",
            )

            pronunciation_path = runtime.media_dir / "sentences" / "sentence.mp3"
            pronunciation_path.write_text("sentence", encoding="utf-8")
            pronunciation_preview = _sentence_preview_view(
                session_id,
                sessions,
                sentence_text="sentence",
                example_html="<b>sentence</b>",
                example_source="custom",
                audio_field="[sound:sentence.mp3]",
                audio_path=pronunciation_path,
                original_audio_field="",
                edit_message=edit_message,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )
            pronunciation_modal = SentencePronunciationModal(
                pronunciation_preview.session_id,
                pronunciation_preview.preview_revision,
                PreviewMessage(edit_message, pronunciation_preview.preview_revision),
                pronunciation_preview.edit_message,
                sessions=pronunciation_preview.sessions,
                sentence_sessions=SentenceAudioSessionService(
                    pronunciation_preview.sessions.store
                ),
                callback_scope=pronunciation_preview.callback_scope,
                presenter=pronunciation_preview.presenter,
                view_factory=EditCardView,
            )
            _text_input_set_value(pronunciation_modal.pronunciation_input, "pin1")
            runtime.raise_raw_audio = RuntimeError("pronunciation failed")
            pronunciation_failed = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await pronunciation_modal.on_submit(pronunciation_failed)
            self.assertEqual(
                pronunciation_failed.followup.sent[0]["content"],
                "Synthesis failed: pronunciation failed",
            )

            runtime.raise_raw_audio = None
            runtime.raw_audio_returns_none = True
            pronunciation_none = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await pronunciation_modal.on_submit(pronunciation_none)
            self.assertEqual(
                pronunciation_none.followup.sent[0]["content"],
                "Synthesis produced no output.",
            )
            runtime.raw_audio_returns_none = False

    async def test_custom_and_current_example_modals_send_preview_views(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            edit_message = FakeDiscordMessage()

            custom_modal = CustomExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(custom_modal.sentence_input, "custom sentence")
            _text_input_set_value(custom_modal.source_input, "")
            custom_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await custom_modal.on_submit(custom_interaction)
            custom_payload = custom_interaction.followup.sent[0]
            self.assertEqual(
                custom_payload["content"],
                "Preview sentence audio:\n> custom sentence\nSource: `custom`",
            )
            self.assertIsInstance(custom_payload["view"], SentencePreviewView)
            self.assertEqual(
                runtime.audio_calls[0]["sentence"],
                f"generated:<b>custom sentence</b> for {TRAD_WUSHI}/{SIMP_WUSHI}",
            )
            self.assertEqual(runtime.audio_calls[0]["term"], TRAD_WUSHI)
            self.assertEqual(runtime.audio_calls[0]["pronunciation"], "wushi")

            current_modal = EditCurrentExampleModal(
                session_id,
                edit_message,
                sessions=sessions,
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _text_input_set_value(current_modal.sentence_input, "edited current")
            current_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await current_modal.on_submit(current_interaction)
            current_payload = current_interaction.followup.sent[0]
            self.assertEqual(
                current_payload["content"],
                "Preview sentence audio:\n> edited current\nSource: `corpus`",
            )
            self.assertIsInstance(current_payload["view"], SentencePreviewView)
            self.assertEqual(
                runtime.audio_calls[1]["sentence"],
                f"generated:<b>edited current</b> for {TRAD_WUSHI}/{SIMP_WUSHI}",
            )
            self.assertEqual(runtime.audio_calls[1]["term"], TRAD_WUSHI)
            self.assertEqual(runtime.audio_calls[1]["pronunciation"], "wushi")

    async def test_example_source_menu_uses_cache_and_fetches_missing_sources(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            presenter = DiscordMessagePresenter()
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            edit_message = FakeDiscordMessage()
            cached_candidate = _example_candidate(
                "cached sentence",
                source="cached",
                source_filter=EXAMPLE_SOURCE_GENERAL,
            )
            _, current = ExamplePickerSessionService(sessions.store).set(
                session_id,
                EditExamplePicker(
                    EXAMPLE_SOURCE_ALL,
                    (
                        EditExampleSourceResult(
                            EXAMPLE_SOURCE_ALL,
                            (cached_candidate,),
                        ),
                        EditExampleSourceResult(
                            EXAMPLE_SOURCE_GENERAL,
                            (cached_candidate,),
                        ),
                        EditExampleSourceResult(EXAMPLE_SOURCE_LLM, ()),
                    ),
                ),
            )

            cached_success_menu = ExampleSourceSelectMenu(
                session_id,
                current.revision,
                edit_message,
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=presenter,
                view_factory=EditCardView,
            )
            _set_select_values(cached_success_menu, [EXAMPLE_SOURCE_GENERAL])
            cached_success_interaction = FakeDiscordInteraction(user_id=123)
            await cached_success_menu.callback(cached_success_interaction)
            self.assertEqual(
                cached_success_interaction.response.edits[0]["content"],
                "Found 1 cached example(s) from General corpora:",
            )
            self.assertIsInstance(
                cached_success_interaction.response.edits[0]["view"], ExampleSelectView
            )

            current = sessions.get(session_id).example_picker
            self.assertIsNotNone(current)
            cached_menu = ExampleSourceSelectMenu(
                session_id,
                current.revision,
                edit_message,
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=presenter,
                view_factory=EditCardView,
            )
            _set_select_values(cached_menu, [EXAMPLE_SOURCE_LLM])
            cached_interaction = FakeDiscordInteraction(user_id=123)
            await cached_menu.callback(cached_interaction)
            self.assertEqual(
                cached_interaction.response.edits[0]["content"],
                "No examples found for LLM. Choose another source:",
            )
            self.assertIsInstance(
                cached_interaction.response.edits[0]["view"], ExampleSourceOnlyView
            )

            _, fetching = ExamplePickerSessionService(sessions.store).set(
                session_id,
                EditExamplePicker(
                    EXAMPLE_SOURCE_ALL,
                    (EditExampleSourceResult(EXAMPLE_SOURCE_ALL, ()),),
                ),
            )
            fetched_menu = ExampleSourceSelectMenu(
                session_id,
                fetching.revision,
                edit_message,
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=presenter,
                view_factory=EditCardView,
            )
            _set_select_values(fetched_menu, [EXAMPLE_SOURCE_GENERAL])
            fetched_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await fetched_menu.callback(fetched_interaction)

            self.assertEqual(
                fetched_interaction.response.edits[0]["content"],
                "Loading examples from General corpora…",
            )
            self.assertEqual(
                fetched_interaction.message.edits[0]["content"],
                "Found 1 example(s) from General corpora:",
            )
            self.assertIsInstance(
                fetched_interaction.message.edits[0]["view"], ExampleSelectView
            )
            self.assertEqual(
                runtime.fetch_calls[0]["source_filter"], EXAMPLE_SOURCE_GENERAL
            )

            runtime.examples = ()
            _, empty_fetching = ExamplePickerSessionService(sessions.store).set(
                session_id,
                EditExamplePicker(
                    EXAMPLE_SOURCE_ALL,
                    (EditExampleSourceResult(EXAMPLE_SOURCE_ALL, ()),),
                ),
            )
            empty_fetch_menu = ExampleSourceSelectMenu(
                session_id,
                empty_fetching.revision,
                edit_message,
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=presenter,
                view_factory=EditCardView,
            )
            _set_select_values(empty_fetch_menu, [EXAMPLE_SOURCE_LLM])
            empty_fetch_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await empty_fetch_menu.callback(empty_fetch_interaction)
            self.assertEqual(
                empty_fetch_interaction.message.edits[0]["content"],
                "No examples found for LLM. Choose another source:",
            )
            self.assertIsInstance(
                empty_fetch_interaction.message.edits[0]["view"], ExampleSourceOnlyView
            )
            runtime.examples = (
                _example_candidate(
                    "runtime example",
                    source="runtime",
                    source_filter=EXAMPLE_SOURCE_GENERAL,
                    example_source="corpus",
                    example_flag="GEN",
                ),
            )

            wrong_user = FakeDiscordInteraction(user_id=999)
            await fetched_menu.callback(wrong_user)
            self.assertEqual(
                wrong_user.response.sent_messages[0]["content"], "Not your session."
            )

            stale_user = FakeDiscordInteraction(user_id=123)
            await fetched_menu.callback(stale_user)
            self.assertEqual(
                stale_user.response.sent_messages[0]["content"],
                "This example picker is no longer current.",
            )

            runtime.raise_example_fetch = RuntimeError("lookup failed")
            _, failing = ExamplePickerSessionService(sessions.store).set(
                session_id,
                EditExamplePicker(
                    EXAMPLE_SOURCE_ALL,
                    (EditExampleSourceResult(EXAMPLE_SOURCE_ALL, ()),),
                ),
            )
            failing_menu = ExampleSourceSelectMenu(
                session_id,
                failing.revision,
                edit_message,
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=presenter,
                view_factory=EditCardView,
            )
            _set_select_values(failing_menu, [EXAMPLE_SOURCE_GENERAL])
            failing_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await failing_menu.callback(failing_interaction)
            self.assertEqual(
                failing_interaction.message.edits[0]["content"],
                "Examples could not be loaded. Choose a source to try again.",
            )
            restored_view = failing_interaction.message.edits[0]["view"]
            self.assertIsInstance(restored_view, ExampleSourceOnlyView)
            self.assertIs(
                ExamplePickerSessionService(sessions.store)
                .get(session_id, restored_view.picker_revision)
                .picker,
                failing.picker,
            )

    async def test_example_picker_timeout_does_not_clear_a_newer_revision(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_edit_session(_sample_state())
            provider = _runtime_provider(runtime, sessions)
            first_picker = EditExamplePicker(
                EXAMPLE_SOURCE_ALL,
                (EditExampleSourceResult(EXAMPLE_SOURCE_ALL, ()),),
            )
            _, first = ExamplePickerSessionService(sessions.store).set(
                session_id,
                first_picker,
            )
            stale_view = ExampleSourceOnlyView(
                session_id,
                first.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            second_picker = EditExamplePicker(
                EXAMPLE_SOURCE_LLM,
                (EditExampleSourceResult(EXAMPLE_SOURCE_LLM, ()),),
            )
            _, second = ExamplePickerSessionService(sessions.store).set(
                session_id,
                second_picker,
            )

            await stale_view.on_timeout()

            self.assertIs(
                ExamplePickerSessionService(sessions.store)
                .get(session_id, second.revision)
                .picker,
                second_picker,
            )

    async def test_example_select_menu_synthesizes_selected_example_preview(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            candidate = _example_candidate(
                "selected sentence",
                source="LLM",
                source_filter=EXAMPLE_SOURCE_LLM,
                example_source=LLM_GENERATED_EXAMPLE_SOURCE,
                example_flag=LLM_GENERATED_EXAMPLE_FLAG,
            )
            _, current = ExamplePickerSessionService(sessions.store).set(
                session_id,
                EditExamplePicker(
                    EXAMPLE_SOURCE_LLM,
                    (EditExampleSourceResult(EXAMPLE_SOURCE_LLM, (candidate,)),),
                ),
            )
            menu = ExampleSelectMenu(
                session_id,
                current.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                picker_sessions=ExamplePickerSessionService(sessions.store),
                sentence_sessions=SentenceAudioSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _set_select_values(menu, ["0"])
            wrong_user = FakeDiscordInteraction(user_id=999)
            await menu.callback(wrong_user)
            self.assertEqual(
                wrong_user.response.sent_messages[0]["content"], "Not your session."
            )

            interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await menu.callback(interaction)

            self.assertEqual(
                interaction.response.defers[0], {"thinking": True, "ephemeral": False}
            )
            payload = interaction.followup.sent[0]
            self.assertEqual(
                payload["content"],
                "Preview sentence audio:\n> selected sentence\nSource: `LLM`",
            )
            preview = payload["view"]
            self.assertIsInstance(preview, SentencePreviewView)
            self.assertEqual(
                preview.preview.example_source,
                LLM_GENERATED_EXAMPLE_SOURCE,
            )
            self.assertEqual(
                preview.preview.example_flag,
                LLM_GENERATED_EXAMPLE_FLAG,
            )
            self.assertEqual(
                runtime.audio_calls[0]["sentence"],
                f"generated:<b>selected sentence</b> for {TRAD_WUSHI}/{SIMP_WUSHI}",
            )
            self.assertEqual(runtime.audio_calls[0]["term"], TRAD_WUSHI)
            self.assertEqual(runtime.audio_calls[0]["pronunciation"], "wushi")

            runtime.raise_sentence_audio = RuntimeError("example failed")
            failed_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await menu.callback(failed_interaction)
            self.assertEqual(
                failed_interaction.followup.sent[0]["content"],
                "Synthesis failed: example failed",
            )
            runtime.raise_sentence_audio = None

            runtime.sentence_audio_returns_none = True
            no_output_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await menu.callback(no_output_interaction)
            self.assertEqual(
                no_output_interaction.followup.sent[0]["content"],
                "Synthesis produced no output.",
            )
            self.assertIsNone(no_output_interaction.followup.sent[0]["view"])
            runtime.sentence_audio_returns_none = False

    async def test_edit_card_view_buttons_open_modals_fetch_examples_and_show_siblings(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            presenter = DiscordMessagePresenter()
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            view = EditCardView(
                session_id, sessions, callback_scope=provider, presenter=presenter
            )

            redo_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Redo Word Audio").callback(redo_interaction)
            self.assertIsInstance(redo_interaction.response.modals[0], WordAudioModal)

            custom_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Custom Example").callback(custom_interaction)
            self.assertIsInstance(
                custom_interaction.response.modals[0], CustomExampleModal
            )

            add_image_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Add Image").callback(add_image_interaction)
            self.assertIsInstance(
                add_image_interaction.response.sent_messages[0]["view"],
                _edit_image.ImageUploadTargetView,
            )

            edit_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Edit Example").callback(edit_interaction)
            self.assertIsInstance(
                edit_interaction.response.modals[0], EditCurrentExampleModal
            )

            empty_session_id = sessions.create(
                _sample_state(example=""),
                user_id=123,
                guild_id=456,
            )
            empty_example_view = EditCardView(
                empty_session_id,
                sessions,
                callback_scope=provider,
                presenter=presenter,
            )
            empty_interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(empty_example_view, "Edit Example").callback(
                empty_interaction
            )
            self.assertEqual(
                empty_interaction.response.sent_messages[0]["content"],
                "This card has no current example to edit.",
            )

            new_example_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(view, "New Example").callback(
                    new_example_interaction
                )
            self.assertEqual(
                new_example_interaction.response.edits[0]["view"].children[0].label,
                "Loading examples…",
            )
            self.assertEqual(
                new_example_interaction.followup.sent[0]["content"],
                "Found 1 example(s) \u2014 pick one:",
            )
            self.assertIsInstance(
                new_example_interaction.followup.sent[0]["view"], ExampleSelectView
            )

            runtime.examples = ()
            no_examples_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "tests.helpers.discord_callbacks.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(view, "New Example").callback(
                    no_examples_interaction
                )
            self.assertEqual(
                no_examples_interaction.followup.sent[0]["content"],
                "No examples found in corpus or Tatoeba.",
            )
            self.assertIsInstance(
                no_examples_interaction.followup.sent[0]["view"], ExampleSourceOnlyView
            )

            strict_state = _sample_state(
                note_key="\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi\u241fs1",
            )
            sibling_session_id = sessions.create(
                strict_state, user_id=123, guild_id=456
            )
            sibling_view = EditCardView(
                sibling_session_id,
                sessions,
                callback_scope=provider,
                presenter=presenter,
            )
            runtime.siblings = [strict_state]
            no_siblings_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.edit_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(sibling_view, "View Siblings").callback(
                    no_siblings_interaction
                )
            self.assertEqual(
                no_siblings_interaction.followup.sent[0]["content"],
                "No split siblings found for this card.",
            )

            runtime.siblings = [
                strict_state,
                _sample_state(note_id=2, note_key=strict_state.note_key[:-1] + "2"),
            ]
            siblings_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.edit_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(sibling_view, "View Siblings").callback(
                    siblings_interaction
                )
            self.assertEqual(
                siblings_interaction.followup.sent[0]["content"],
                "Select a split sibling to edit.",
            )

            wrong_user = FakeDiscordInteraction(user_id=999)
            await _item_with_label(view, "Redo Word Audio").callback(wrong_user)
            self.assertEqual(
                wrong_user.response.sent_messages[0]["content"], "Not your session."
            )

    async def test_edit_card_view_rejects_non_owner_for_every_editor_action(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state(
                note_key=("\u52d9\u5be6\u241f\u52a1\u5b9e\u241fverb\u241fwushi\u241fs1")
            )
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            view = EditCardView(
                session_id,
                sessions,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )

            for label in (
                "New Example",
                "Edit Example",
                "Custom Example",
                "Custom Definition",
                "Lookup Definition",
                "Add Image",
                "View Siblings",
                "Rebuild Card",
            ):
                interaction = FakeDiscordInteraction(user_id=999)
                await _item_with_label(view, label).callback(interaction)
                self.assertEqual(
                    interaction.response.sent_messages[-1]["content"],
                    "Not your session.",
                )
            view.stop()

    async def test_edit_card_definition_failures_and_rebuild_delegate_are_explicit(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_edit_session(_sample_state())
            provider = _runtime_provider(runtime, sessions)
            view = EditCardView(
                session_id,
                sessions,
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
            )

            with (
                patch.object(
                    runtime,
                    "lookup_definition",
                    side_effect=RuntimeError("dictionary failed"),
                ),
                patch(
                    "anki_builder_app.interfaces.discord.workflows.edit_cards.asyncio.to_thread",
                    new=_immediate_to_thread,
                ),
            ):
                failed = FakeDiscordInteraction()
                await _item_with_label(view, "Lookup Definition").callback(failed)
            self.assertEqual(
                failed.followup.sent[-1]["content"],
                "Definition lookup is unavailable. Please try again.",
            )

            missing = FakeDiscordInteraction()
            with patch(
                "anki_builder_app.interfaces.discord.workflows.edit_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(view, "Lookup Definition").callback(missing)
            self.assertEqual(
                missing.followup.sent[-1]["content"],
                "No definition found: disabled",
            )

            custom = FakeDiscordInteraction()
            await view.apply_custom_definition(
                custom,
                DefinitionOverride("manual definition", source=""),
            )
            self.assertIsInstance(
                custom.response.sent_messages[-1]["view"],
                DefinitionUpdatePreviewView,
            )

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.send_rebuild_preview",
                new_callable=AsyncMock,
            ) as send_rebuild:
                interaction = FakeDiscordInteraction()
                await _item_with_label(view, "Rebuild Card").callback(interaction)
            self.assertIs(send_rebuild.await_args.kwargs["view_factory"], EditCardView)
            view.stop()

    def test_edit_card_view_removes_template_unsupported_actions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            runtime.card_template = CardTemplate(
                template_id="minimal",
                required_fields=("Expression",),
                note_key_field="Key",
                lookup_fields=("Expression",),
                edit_state_fields=EditStateFieldMap(primary="Expression"),
            )
            state = NoteEditState(
                note_id=1,
                note_key="key",
                revision="test-revision",
                fields={"Key": "key", "Expression": "term"},
                template_id="minimal",
            )
            session_id, sessions = _store_edit_session(state)

            view = EditCardView(
                session_id,
                sessions,
                callback_scope=_runtime_provider(runtime, sessions),
                presenter=DiscordMessagePresenter(),
            )

            self.assertEqual(view.children, [])
            view.stop()

    async def test_rebuild_confirm_view_uses_revisioned_runtime_lifecycle(self) -> None:
        with TemporaryDirectory() as temp_dir:
            media_dir = Path(temp_dir) / "media"
            runtime = FakeUiRuntime(media_dir)
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            old_word = media_dir / "old-word.mp3"
            old_word.write_text("old", encoding="utf-8")
            old_sentence = media_dir / "sentences" / "old-sentence.mp3"
            old_sentence.write_text("old", encoding="utf-8")
            new_word = media_dir / "new-word.mp3"
            new_word.write_text("new", encoding="utf-8")
            new_sentence = media_dir / "sentences" / "new-sentence.mp3"
            new_sentence.write_text("new", encoding="utf-8")
            edit_message = FakeDiscordMessage()
            preview = RebuildPreview(
                field_updates=tuple(
                    {
                        "Traditional": "new-trad",
                        "Definition": "new definition",
                        "DefinitionSource": "missing",
                        "DefinitionFlag": "",
                        "Audio": "[sound:new-word.mp3]",
                        "SentenceAudio": "[sound:new-sentence.mp3]",
                    }.items()
                ),
                word_audio_path=new_word,
                sentence_audio_path=new_sentence,
                original_word_audio_field="[sound:old-word.mp3]",
                original_sentence_audio_field="[sound:old-sentence.mp3]",
                alt_form_patches=(
                    AltFormPatch(
                        term="variant",
                        canonical_candidates=("canonical",),
                    ),
                ),
            )
            _, current = RebuildSessionService(sessions.store).set_preview(
                session_id,
                preview,
            )
            view = RebuildConfirmView(
                session_id,
                current.revision,
                edit_message,
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )

            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                choice = next(child for child in view.children if isinstance(child, discord.ui.Select))
                choice._values = ["current"]
                await choice.callback(FakeDiscordInteraction(user_id=123))
                await _item_with_label(view, "Save").callback(FakeDiscordInteraction(user_id=123))

            first_update = runtime.update_calls[0]
            self.assertEqual(first_update["fields"]["Definition"], "old definition")
            self.assertEqual(first_update["fields"]["DefinitionSource"], "wiktionary")
            self.assertTrue(old_word.exists())
            self.assertTrue(old_sentence.exists())
            self.assertTrue(runtime.rebuild_save_calls[0]["preserve_definition"])
            self.assertIsNone(sessions.get(session_id).rebuild_preview)
            edit_message.edits[-1]["view"].stop()

            discard_path = media_dir / "discard.mp3"
            discard_path.write_text("discard", encoding="utf-8")
            discard_preview = RebuildPreview(
                field_updates=(),
                word_audio_path=discard_path,
                sentence_audio_path=None,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )
            _, discard_current = RebuildSessionService(
                sessions.store
            ).set_preview(
                session_id,
                discard_preview,
            )
            discard_view = RebuildConfirmView(
                session_id,
                discard_current.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            discard_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(discard_view, "Discard").callback(
                    discard_interaction
                )
            self.assertFalse(discard_path.exists())
            self.assertEqual(
                discard_interaction.message.edits[-1]["content"], "Discarded."
            )
            self.assertIs(runtime.rebuild_discard_calls[-1], discard_preview)

            wrong_user = FakeDiscordInteraction(user_id=999)
            await _item_with_label(discard_view, "Save").callback(wrong_user)
            self.assertEqual(
                wrong_user.response.sent_messages[0]["content"], "Not your session."
            )

            failed_preview = RebuildPreview(
                field_updates=(("Traditional", "new-trad"),),
                word_audio_path=None,
                sentence_audio_path=None,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )
            _, failed_current = RebuildSessionService(
                sessions.store
            ).set_preview(
                session_id,
                failed_preview,
            )
            failed_view = RebuildConfirmView(
                session_id,
                failed_current.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            runtime.raise_update = RuntimeError("rebuild boom")
            failed_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await _item_with_label(failed_view, "Save").callback(failed_interaction)
            self.assertEqual(
                failed_interaction.followup.sent[0]["content"],
                "The card operation could not finish. Review the current result before retrying.",
            )
            self.assertIs(
                RebuildSessionService(sessions.store).get_preview(
                    session_id,
                    failed_current.revision,
                ).preview,
                failed_preview,
            )
            failed_view.stop()
            runtime.raise_update = None

            timeout_word = media_dir / "timeout-rebuild-word.mp3"
            timeout_sentence = media_dir / "sentences" / "timeout-rebuild-sentence.mp3"
            timeout_word.write_text("word", encoding="utf-8")
            timeout_sentence.write_text("sentence", encoding="utf-8")
            timeout_preview = RebuildPreview(
                field_updates=(),
                word_audio_path=timeout_word,
                sentence_audio_path=timeout_sentence,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )
            _, timeout_current = RebuildSessionService(
                sessions.store
            ).set_preview(
                session_id,
                timeout_preview,
            )
            timeout_view = RebuildConfirmView(
                session_id,
                timeout_current.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await timeout_view.on_timeout()
            timeout_view.stop()
            self.assertFalse(timeout_word.exists())
            self.assertFalse(timeout_sentence.exists())
            self.assertIsNone(sessions.get(session_id).rebuild_preview)

    async def test_rebuild_confirm_view_rejects_stale_save_and_timeout(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            session_id, sessions = _store_edit_session(_sample_state())
            provider = _runtime_provider(runtime, sessions)
            first_path = runtime._write_audio(runtime.media_dir, "first.mp3")
            second_path = runtime._write_audio(runtime.media_dir, "second.mp3")
            first_preview = RebuildPreview(
                field_updates=(("Traditional", "first"),),
                word_audio_path=first_path,
                sentence_audio_path=None,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )
            second_preview = RebuildPreview(
                field_updates=(("Traditional", "second"),),
                word_audio_path=second_path,
                sentence_audio_path=None,
                original_word_audio_field="",
                original_sentence_audio_field="",
                alt_form_patches=(),
            )
            _, first = RebuildSessionService(sessions.store).set_preview(
                session_id,
                first_preview,
            )
            view = RebuildConfirmView(
                session_id,
                first.revision,
                FakeDiscordMessage(),
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            _, second = RebuildSessionService(sessions.store).set_preview(
                session_id,
                second_preview,
            )

            interaction = FakeDiscordInteraction(user_id=123)
            await _item_with_label(view, "Save").callback(interaction)
            await view.on_timeout()
            view.stop()

            self.assertEqual(
                interaction.response.sent_messages[0]["content"],
                "This rebuild preview is no longer current.",
            )
            self.assertEqual(runtime.rebuild_save_calls, [])
            self.assertEqual(runtime.rebuild_discard_calls, [])
            self.assertTrue(first_path.exists())
            self.assertTrue(second_path.exists())
            self.assertIs(
                RebuildSessionService(sessions.store)
                .get_preview(session_id, second.revision)
                .preview,
                second_preview,
            )

    async def test_send_rebuild_preview_uses_runtime_boundary(self) -> None:
        with TemporaryDirectory() as temp_dir:
            runtime = FakeUiRuntime(Path(temp_dir) / "media")
            state = _sample_state()
            session_id, sessions = _store_edit_session(state)
            provider = _runtime_provider(runtime, sessions)
            audio_path = runtime._write_audio(runtime.media_dir, "rebuilt-word.mp3")
            sentence_path = runtime._write_audio(
                runtime.media_dir / "sentences", "rebuilt-sentence.mp3"
            )
            runtime.next_rebuild_preview = RebuildPreview(
                field_updates=tuple(
                    {
                        **state.fields,
                        "Pinyin": "new-pin",
                        "Definition": "new definition",
                        "AltForms": "variant",
                    }.items()
                ),
                word_audio_path=audio_path,
                sentence_audio_path=sentence_path,
                original_word_audio_field=state.fields["Audio"],
                original_sentence_audio_field=state.fields["SentenceAudio"],
                alt_form_patches=(),
            )

            interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await send_rebuild_preview(
                    interaction,
                    word=TRAD_WUSHI,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=RebuildSessionService(sessions.store),
                    callback_scope=provider,
                    presenter=DiscordMessagePresenter(),
                    view_factory=EditCardView,
                )

            self.assertEqual(
                interaction.followup.sent[-2]["content"],
                f"Rebuilding {TRAD_WUSHI} (Verb).",
            )
            self.assertEqual(
                interaction.followup.sent[-1]["content"],
                f"Rebuild preview: {TRAD_WUSHI}",
            )
            self.assertIsInstance(
                interaction.followup.sent[-1]["view"], RebuildConfirmView
            )
            current = sessions.get(session_id).rebuild_preview
            self.assertIsNotNone(current)
            self.assertIs(current.preview, runtime.next_rebuild_preview)
            self.assertEqual(runtime.rebuild_creation_calls, [state])

            replacement_path = runtime._write_audio(
                runtime.media_dir, "replacement.mp3"
            )
            replacement_preview = RebuildPreview(
                field_updates=tuple(state.fields.items()),
                word_audio_path=replacement_path,
                sentence_audio_path=None,
                original_word_audio_field=state.fields["Audio"],
                original_sentence_audio_field=state.fields["SentenceAudio"],
                alt_form_patches=(),
            )
            runtime.next_rebuild_preview = replacement_preview
            replacement_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await send_rebuild_preview(
                    replacement_interaction,
                    word=TRAD_WUSHI,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=RebuildSessionService(sessions.store),
                    callback_scope=provider,
                    presenter=DiscordMessagePresenter(),
                    view_factory=EditCardView,
                )

            replacement_current = sessions.get(session_id).rebuild_preview
            self.assertIsNotNone(replacement_current)
            self.assertIs(replacement_current.preview, replacement_preview)
            self.assertFalse(audio_path.exists())
            self.assertFalse(sentence_path.exists())
            self.assertTrue(replacement_path.exists())
            self.assertIs(runtime.rebuild_discard_calls[-1], current.preview)
            interaction.followup.sent[-1]["view"].stop()

            RebuildSessionService(sessions.store).begin_preview_save(
                session_id,
                replacement_current.revision,
            )
            blocked_path = runtime._write_audio(runtime.media_dir, "blocked.mp3")
            blocked_preview = RebuildPreview(
                field_updates=tuple(state.fields.items()),
                word_audio_path=blocked_path,
                sentence_audio_path=None,
                original_word_audio_field=state.fields["Audio"],
                original_sentence_audio_field=state.fields["SentenceAudio"],
                alt_form_patches=(),
            )
            runtime.next_rebuild_preview = blocked_preview
            blocked_interaction = FakeDiscordInteraction(user_id=123)
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await send_rebuild_preview(
                    blocked_interaction,
                    word=TRAD_WUSHI,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=RebuildSessionService(sessions.store),
                    callback_scope=provider,
                    presenter=DiscordMessagePresenter(),
                    view_factory=EditCardView,
                )

            self.assertEqual(
                blocked_interaction.followup.sent[-1]["content"],
                "A card preview is being prepared or saved. Please wait.",
            )
            self.assertTrue(blocked_path.exists())
            self.assertNotIn(blocked_preview, runtime.rebuild_discard_calls)
            self.assertEqual(len(runtime.rebuild_creation_calls), 2)
            self.assertTrue(blocked_interaction.followup.sent[-1]["ephemeral"])
            RebuildSessionService(sessions.store).cancel_preview_save(
                session_id,
                replacement_current.revision,
            )
            replacement_interaction.followup.sent[-1]["view"].stop()

            unsupported_template = CardTemplate(
                template_id="no-rebuild",
                required_fields=("Expression",),
                note_key_field="Key",
                lookup_fields=("Expression",),
                edit_state_fields=EditStateFieldMap(primary="Expression"),
            )
            unsupported_runtime = FakeUiRuntime(Path(temp_dir) / "unsupported")
            unsupported_runtime.card_template = unsupported_template
            unsupported_provider = _runtime_provider(unsupported_runtime, sessions)
            unsupported_state = NoteEditState(
                note_id=2,
                note_key="key",
                revision="test-revision",
                fields={"Expression": "word"},
                template_id=unsupported_template.template_id,
            )
            unsupported_session_id = sessions.create(
                unsupported_state,
                user_id=123,
                guild_id=456,
            )
            unsupported_interaction = FakeDiscordInteraction(user_id=123)
            await send_rebuild_preview(
                unsupported_interaction,
                word="word",
                session_id=unsupported_session_id,
                sessions=sessions,
                rebuild_sessions=RebuildSessionService(sessions.store),
                callback_scope=unsupported_provider,
                presenter=DiscordMessagePresenter(),
                view_factory=EditCardView,
            )
            self.assertIn(
                "does not support rebuild",
                unsupported_interaction.followup.sent[-1]["content"],
            )

            failed_interaction = FakeDiscordInteraction(user_id=123)
            runtime.raise_rebuild_creation = RuntimeError("no rebuild")
            with patch(
                "anki_builder_app.interfaces.discord.workflows.rebuild_cards.asyncio.to_thread",
                new=_immediate_to_thread,
            ):
                await send_rebuild_preview(
                    failed_interaction,
                    word=TRAD_WUSHI,
                    session_id=session_id,
                    sessions=sessions,
                    rebuild_sessions=RebuildSessionService(sessions.store),
                    callback_scope=provider,
                    presenter=DiscordMessagePresenter(),
                    view_factory=EditCardView,
                )
            self.assertEqual(
                failed_interaction.followup.sent[-1]["content"],
                "Recreation failed: no rebuild",
            )
            runtime.raise_rebuild_creation = None


class DefinitionCallbackConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_definition_callbacks_leave_control_and_lookup_available(self) -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=4))
        provider = ProviderExecutor(ProviderWorkConfig(4, 4, 2, 1))
        lookup = LookupExecutor(LookupWorkConfig(2, 2, 1, 1))
        release = threading.Event()
        started = asyncio.Queue()
        tasks = []
        interactions = []

        class Container:
            def __init__(self, delegate):
                self.delegate = delegate

            def __call__(self, context):
                return self.delegate(context)

            def get(self, dependency):
                if dependency is ProviderExecutor:
                    return provider
                return self.delegate.get(dependency)

        with TemporaryDirectory() as directory:
            runtime = FakeUiRuntime(Path(directory) / "media")

            def blocked_definition(state):
                loop.call_soon_threadsafe(started.put_nowait, state)
                if not release.wait(timeout=5):
                    raise TimeoutError("test provider was not released")
                return DefinitionLookupResult(status="ok", decision="accept",
                    definition_en="A definition", definition_source="llm_synthesis:zhwiki")

            runtime.lookup_definition = blocked_definition
            try:
                for user_id in (123, 123, 124, 124):
                    session_id, sessions = _store_edit_session(_sample_state(), user_id=user_id)
                    scope = _runtime_provider(runtime, sessions)
                    scope = replace(scope, container=Container(scope.container),
                        context=replace(scope.context, user_id=user_id))
                    view = EditCardView(session_id, sessions, callback_scope=scope,
                        presenter=DiscordMessagePresenter())
                    interaction = FakeDiscordInteraction(user_id=user_id)
                    interactions.append(interaction)
                    tasks.append(asyncio.create_task(
                        _item_with_label(view, "Lookup Definition").callback(interaction)))
                for _ in range(4):
                    await asyncio.wait_for(started.get(), timeout=2)
                self.assertEqual(await asyncio.wait_for(asyncio.to_thread(lambda: "control"), 1), "control")
                self.assertEqual(await asyncio.wait_for(lookup.run(125, lambda: "dictionary"), 1), "dictionary")
                self.assertTrue(all(not task.done() for task in tasks))
            finally:
                release.set()
                await asyncio.gather(*tasks)
                await provider.aclose()
                await lookup.aclose()
            for interaction in interactions:
                self.assertEqual(interaction.followup.sent[0]["content"], "Review definition update.")


if __name__ == "__main__":
    unittest.main()
