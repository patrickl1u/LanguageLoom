"""Shared selective workflows; deterministic external-port fakes."""

from __future__ import annotations
from anki_builder_app.content.examples.beginner import (
    INITIAL_BEGINNER_POLICY,
    ChineseBeginnerExampleRanker,
)
from anki_builder_app.content.examples.beginner_tatoeba import BeginnerCandidateResult
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from tests.helpers.beginner_forms import FormDictionaryFixture
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.libs.anki_connect.models import ExistingNote
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusSourcePolicy,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.definition_lookup import (
    DefinitionEvidenceSentence,
    DefinitionLookupResult,
)
from anki_builder_app.content.dictionaries.entries import mandarin_pronunciation_option
from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    ExampleJudgementResult,
)
from anki_builder_app.deck_content.templates import CardTemplate, ChineseVocabTemplate
from anki_builder_app.deck_content.models import (
    CardPositioningResult,
    QueuePositioningBatch,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.deck_content.auto_split_mutation_journal import (
    AutoSplitMutationEntrypoint,
    AutoSplitMutationPhase,
    AutoSplitMutationRecord,
)
from anki_builder_app.deck_content.mutation_results import MutationIdentity
from anki_builder_app.deck_content.workflows.selective_add_examples import (
    SelectiveSenseExampleWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_preview import (
    SelectiveSensePreviewWorkflow,
)
from anki_builder_app.deck_content.workflows.selective_add_unsplit import (
    SelectiveUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.sense_split_cards import (
    SenseSplitCardWorkflow,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    DictionarySenseData,
    PreparedSentenceAudioInput as GeneratedSentenceAudioInput,
    GeneratedWordAudioInput,
    LanguagePack,
    LanguageExample,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.languages.chinese.script import to_simplified
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


TERM = "\u8a8d\u540c"


SECONDARY = "\u8ba4\u540c"


MISSING_TERM = "\u721b\u5c3e\u5a03"


MISSING_SECONDARY = "\u70c2\u5c3e\u5a03"


MISSING_PINYIN = "lan4 wei3 wa2"


MISSING_EXAMPLE_TEXT = (
    "\u6210\u5c31\u672a\u5982\u9810\u671f\u7684\u5b69\u5b50"
    "\u88ab\u8b14\u7a31\u70ba\u300c\u721b\u5c3e\u5a03\u300d\u3002"
)


def _workflow(
    *,
    corpus_provider: "FakeCorpusProvider | None" = None,
    example_provider: "FakeAddCardExampleProvider | None" = None,
    sense_fallback_provider: "FakeSenseFallbackProvider | None" = None,
    definition_lookup_provider: "FakeDefinitionLookupProvider | None" = None,
    tatoeba_provider: "FakeContentExampleProvider | None" = None,
    language_pack: "LanguagePack | None" = None,
    existing_note_keys: tuple[str, ...] = (),
    client_factory: "FakeAnkiClientFactory | None" = None,
    positioning_service: "FakePositioningService | None" = None,
    audio_facade: "FakeAudioFacade | None" = None,
    repository_session_events: list[str] | None = None,
    card_template: "CardTemplate | None" = None,
    owner_user_id: int | None = None,
    lookup_deck_name: str = "",
) -> SelectiveWorkflowFixture:
    template = card_template or ChineseVocabTemplate()
    language_pack = language_pack or SelectiveLanguagePack()
    profile = StudyProfile(
        profile_id="profile-selective",
        display_name="Profile Selective",
        anki_runtime_id="primary",
        deck_name="Chinese::Selected",
        model_name="Chinese JSON Vocab+++",
        lookup_deck_name=lookup_deck_name,
        language_pack_id=language_pack.pack_id,
        card_template_id=template.template_id,
        owner_user_id=owner_user_id,
    )
    repository = AnkiNoteRepository(
        profile=profile,
        client=(
            client_factory
            or FakeAnkiClientFactory(existing_note_keys=existing_note_keys)
        ).create(),
        required_fields=template.required_fields,
        note_key_field=template.note_key_field,
        audit_logger=FakeAuditLogger(),
        audit_context=AuditContext(
            operation_id="test-operation",
            profile_id=profile.profile_id,
            actor_user_id=123,
        ),
        operation_id="selective-add-test",
    )
    positioning_service = positioning_service or FakePositioningService()
    audio_facade = audio_facade or FakeAudioFacade()
    image_repository = FakeImageRepository()
    corpus_provider = corpus_provider or FakeCorpusProvider(())
    tatoeba_provider = tatoeba_provider or FakeContentExampleProvider()
    sense_fallback_provider = sense_fallback_provider or FakeSenseFallbackProvider()
    definition_lookup_provider = (
        definition_lookup_provider
        or FakeDefinitionLookupProvider(DefinitionLookupResult(status="disabled"))
    )
    example_provider = example_provider or FakeAddCardExampleProvider(None)
    media_dir = Path("runtime/test-media")
    repository_sessions = FakeRepositorySessions(
        repository,
        events=repository_session_events,
    )
    sync_coordinator = ImmediateMutationSyncCoordinator()
    return SelectiveWorkflowFixture(
        profile=profile,
        repository=repository,
        repository_sessions=repository_sessions,
        preview=SelectiveSensePreviewWorkflow(
            repository_sessions=repository_sessions,
            card_template=template,
            language_pack=language_pack,
            definition_lookup_provider=definition_lookup_provider,
            example_difficulty=profile.example_difficulty,
        ),
        examples=SelectiveSenseExampleWorkflow(
            language_pack=language_pack,
            corpus_provider=corpus_provider,
            corpus_source_registry=_source_registry(),
            tatoeba_provider=tatoeba_provider,
            sense_fallback_provider=sense_fallback_provider,
            beginner_tatoeba_provider=FakeBeginnerExampleCandidateProvider(),
            example_lookup_timeout_seconds=1.0,
            beginner_ranker=ChineseBeginnerExampleRanker(
                FakeFrequencies(), to_simplified, INITIAL_BEGINNER_POLICY,
            ),
            beginner_forms=BeginnerFormPolicy(FormDictionaryFixture()),
        ),
        split=SenseSplitCardWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=template,
            positioning_services=FakePositioningServiceFactory(positioning_service),
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            media_dir=media_dir,
            mutation_identity=MutationIdentity("selective-split-test"),
            app_user_id=1,
            sync_coordinator=sync_coordinator,
            mutation_journal=FakeAutoSplitMutationJournal(),
        ),
        unsplit=SelectiveUnsplitAddWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=template,
            positioning_services=FakePositioningServiceFactory(positioning_service),
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            media_dir=media_dir,
            example_provider=example_provider,
            sense_fallback_provider=sense_fallback_provider,
            mutation_identity=MutationIdentity("selective-unsplit-test"),
            sync_coordinator=ImmediateMutationSyncCoordinator(),
        ),
        sync_coordinator=sync_coordinator,
    )


@dataclass(frozen=True)
class SelectiveWorkflowFixture:
    """Related selective services sharing one test profile and repository."""

    profile: StudyProfile
    repository: AnkiNoteRepository
    repository_sessions: FakeRepositorySessions
    preview: SelectiveSensePreviewWorkflow
    examples: SelectiveSenseExampleWorkflow
    split: SenseSplitCardWorkflow
    unsplit: SelectiveUnsplitAddWorkflow
    sync_coordinator: ImmediateMutationSyncCoordinator


def _source_registry() -> CorpusExampleSourceRegistry:
    return CorpusExampleSourceRegistry(
        (
            CorpusSourcePolicy(
                source_id="general",
                display_label="General",
                source_type="sqlite_index",
                latency_class="sync",
                allowed_in_add_card_auto=True,
                allowed_in_edit_picker=True,
                requires_review_before_auto_apply=False,
            ),
            CorpusSourcePolicy(
                source_id="mnbvc",
                display_label="MNBVC",
                source_type="local_mnbvc_index",
                latency_class="batch_background",
                allowed_in_add_card_auto=False,
                allowed_in_edit_picker=True,
                requires_review_before_auto_apply=True,
            ),
        )
    )


def _definition_lookup_result() -> DefinitionLookupResult:
    return DefinitionLookupResult(
        status="ok",
        decision="accept",
        definition_en=(
            "A slang term for children whose achievements or life prospects "
            "fall far short of expectations."
        ),
        part_of_speech="Noun",
        register="slang",
        confidence=0.95,
        evidence=(
            DefinitionEvidenceSentence(
                index=1,
                lookup_term=MISSING_TERM,
                zh=MISSING_EXAMPLE_TEXT,
                translation="",
                source="zhwiki",
                source_id="zhwiki",
                ref="zhwiki:lanweiwa:1",
                score=100.0,
                example_source="corpus",
                example_flag="zhwiki",
            ),
        ),
        evidence_sentence_indices=(1,),
        useful_example_indices=(1,),
        search_cues=(MISSING_TERM, MISSING_SECONDARY),
        reason="Exact zhwiki evidence supports this slang noun.",
    )


class SelectiveLanguagePack(LanguagePack):
    """Language pack fake with two senses for one POS."""

    pack_id = "test"

    def lookup_terms(self, word: str) -> list[str]:
        return [word]

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        if term == "patch":
            rows = ({"traditional": TERM, "simplified": SECONDARY, "patches": ["alt"]},)
        else:
            rows = ({"traditional": TERM, "simplified": SECONDARY},)
        return DictionaryLookupResult(
            requested_term=term,
            match=DictionaryMatch(term, rows, "exact"),
        )

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        if term == "patch":
            return DictionaryForms("patch", "patch")
        return DictionaryForms(TERM, SECONDARY)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(),
            pronunciation="ren4 tong2",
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
        if term == "patch":
            return [
                DictionaryBundle(
                    part_of_speech_key="verb",
                    part_of_speech_label="Verb",
                    definitions=("Alternative form of \u8a8d\u540c",),
                    example_text="",
                    pronunciation=seed.pronunciation,
                    source_url="https://example.invalid/dict",
                    entries=(),
                )
            ]
        return [
            DictionaryBundle(
                part_of_speech_key="verb",
                part_of_speech_label="Verb",
                definitions=("to approve or agree with", "to identify with"),
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="https://example.invalid/dict",
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        return "https://example.invalid/dict"

    def usage_notes(
        self, bundles: list[DictionaryBundle], primary: str, term: str
    ) -> str:
        return ""

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        return []

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        return []

    def canonical_lookup_term(self, term: str) -> str:
        return term

    def secondary_form(self, term: str) -> str:
        return SECONDARY

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        return pronunciation

    def character_breakdown(self, primary: str, secondary: str) -> str:
        return ""

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [primary, secondary]

    def format_example_html(
        self, example_text: str, primary: str, secondary: str
    ) -> str:
        return example_text

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        return GeneratedWordAudioInput(
            term_text=primary or term, pronunciation_hint=pronunciation
        )

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedSentenceAudioInput:
        return GeneratedSentenceAudioInput(
            sentence_text=example_html,
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )


class MultiReadingSenseLanguagePack(SelectiveLanguagePack):
    """Language pack fake with Putonghua and Guoyu for one sense."""

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        putonghua = mandarin_pronunciation_option(
            "pi\u00e1nyi",
            ("putonghua", "standard"),
        )
        guoyu = mandarin_pronunciation_option(
            "pi\u00e1ny\u00ed",
            ("guoyu", "standard"),
        )
        return [
            DictionaryBundle(
                part_of_speech_key="adj",
                part_of_speech_label="Adjective",
                definitions=("cheap; inexpensive",),
                example_text="",
                pronunciation=putonghua.value,
                source_url="https://example.invalid/dict",
                senses=(
                    DictionarySenseData(
                        "cheap; inexpensive",
                        (putonghua, guoyu),
                    ),
                ),
                pronunciation_options=(putonghua, guoyu),
            )
        ]


class MissingDefinitionLanguagePack(SelectiveLanguagePack):
    """Language pack fake for a term with forms/pronunciation but no definition."""

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        return DictionaryLookupResult(requested_term=term)

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        return DictionaryForms(MISSING_TERM, MISSING_SECONDARY)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(),
            pronunciation=MISSING_PINYIN,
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
                part_of_speech_key="",
                part_of_speech_label="",
                definitions=(),
                example_text="",
                pronunciation=seed.pronunciation,
                source_url="",
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        return ""

    def usage_notes(
        self, bundles: list[DictionaryBundle], primary: str, term: str
    ) -> str:
        return ""

    def secondary_form(self, term: str) -> str:
        return MISSING_SECONDARY

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [primary, secondary]


class FakeFrequencies:
    """Unchanging offline frequency evidence for workflow journeys."""

    def frequencies(self, terms, *, deadline_monotonic):
        return FrequencyLookupResult({term: 1000 for term in terms})


class FakeCorpusProvider:
    """Corpus lookup fake for selective example retrieval."""

    def __init__(self, candidates: tuple[CorpusExampleCandidate, ...]) -> None:
        self.candidates = candidates
        self.calls: list[CorpusExampleQuery] = []

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        self.calls.append(query)
        return CorpusExampleLookupResult(self.candidates[: query.max_results], ())


class FakeDefinitionLookupProvider:
    """Definition lookup fake for explicit rare-word lookup tests."""

    def __init__(self, result: DefinitionLookupResult) -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    def lookup(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms,
    ) -> DefinitionLookupResult:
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


class FakeBeginnerExampleCandidateProvider:
    def find_candidates(self, *, term: str, pos: str, preserve_script_distinctions: bool, deadline_monotonic: float) -> BeginnerCandidateResult:
        return BeginnerCandidateResult((), "complete")


class FakeContentExampleProvider:
    """Tatoeba/content provider fake."""

    def __init__(self, result=None) -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    def find(self, *, term: str, primary: str, secondary: str, pos: str):
        self.calls.append(
            {"term": term, "primary": primary, "secondary": secondary, "pos": pos}
        )
        return self.result


class FakeAutoSplitMutationJournal:
    """In-memory phase journal fake for selective family tests."""

    def __init__(self) -> None:
        self.records: dict[str, AutoSplitMutationRecord] = {}

    def prepare(
        self,
        *,
        operation_id: str,
        app_user_id: int,
        profile_id: str,
        entrypoint: AutoSplitMutationEntrypoint,
        payload: dict[str, object],
    ) -> AutoSplitMutationRecord:
        if operation_id in self.records:
            raise RuntimeError("operation already exists")
        record = AutoSplitMutationRecord(
            operation_id=operation_id,
            app_user_id=app_user_id,
            profile_id=profile_id,
            entrypoint=entrypoint,
            phase=AutoSplitMutationPhase.PREPARED,
            payload=payload,
            error_code="",
        )
        self.records[operation_id] = record
        return record

    def advance(
        self,
        operation_id: str,
        *,
        expected_phase: AutoSplitMutationPhase,
        next_phase: AutoSplitMutationPhase,
        payload: dict[str, object],
        error_code: str = "",
    ) -> AutoSplitMutationRecord:
        current = self.records[operation_id]
        if current.phase is not expected_phase:
            raise RuntimeError("mutation phase changed")
        record = AutoSplitMutationRecord(
            operation_id=current.operation_id,
            app_user_id=current.app_user_id,
            profile_id=current.profile_id,
            entrypoint=current.entrypoint,
            phase=next_phase,
            payload=payload,
            error_code=error_code,
        )
        self.records[operation_id] = record
        return record

    def record_by_id(self, operation_id: str) -> AutoSplitMutationRecord | None:
        return self.records.get(operation_id)

    def incomplete_for_user(
        self, app_user_id: int
    ) -> tuple[AutoSplitMutationRecord, ...]:
        return tuple(
            record
            for record in self.records.values()
            if record.app_user_id == app_user_id
            and record.phase is not AutoSplitMutationPhase.COMMITTED
        )


class FakeAddCardExampleProvider:
    """Add-card example provider fake."""

    def __init__(self, result: LanguageExample | None) -> None:
        self.result = result
        self.calls: list[dict[str, object]] = []

    def find(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
        language_pack: LanguagePack,
    ) -> LanguageExample | None:
        self.calls.append(
            {
                "term": term,
                "primary": primary,
                "secondary": secondary,
                "pos_label": pos_label,
                "definitions": definitions,
                "language_pack": language_pack,
            }
        )
        return self.result


class FakeSenseFallbackProvider:
    """Sense fallback fake for explicit generated-example tests."""

    def __init__(
        self,
        *,
        generation: ExampleGenerationResult | None = None,
        judgement: ExampleJudgementResult | None = None,
    ) -> None:
        self.generation = generation or ExampleGenerationResult(status="disabled")
        self.judgement = judgement or ExampleJudgementResult(status="disabled")
        self.generation_calls: list[object] = []
        self.judgement_calls: list[object] = []

    def generate_definition(self, task, *, deadline_monotonic=None):
        raise AssertionError("definition fallback should not be used")

    def generate_examples(self, task, *, candidate_count=4, deadline_monotonic=None):
        self.generation_calls.append(task)
        return self.generation

    def judge_examples(self, task, generation, *, deadline_monotonic=None):
        self.judgement_calls.append((task, generation))
        return self.judgement


class FakeAudioFacade:
    """Audio facade fake that keeps candidates media-free."""

    def __init__(self) -> None:
        self.word_calls: list[tuple[str, str, str, bool]] = []
        self.sentence_calls: list[tuple[str, str, str, str, bool]] = []

    def synthesize_word(
        self,
        trad: str,
        pinyin: str = "",
        output_dir: str = "media",
        force_refresh: bool = False,
    ) -> tuple[str, None]:
        self.word_calls.append((trad, pinyin, output_dir, force_refresh))
        return "", None

    def strip_html_for_tts(self, text: str) -> str:
        return text

    def synthesize_sentence(
        self,
        sentence: str,
        term: str,
        pinyin: str,
        output_dir: str,
        force_refresh: bool = False,
    ) -> tuple[str, None]:
        self.sentence_calls.append((sentence, term, pinyin, output_dir, force_refresh))
        return "", None


class FakeImageRepository:
    """Image map repository fake."""

    def load(self) -> dict[str, str]:
        return {}


class FakePositioningService:
    """Record selective-add queue positioning calls."""

    def __init__(self) -> None:
        self.move_calls: list[dict[str, object]] = []
        self.frequency_calls: list[dict[str, object]] = []
        self.fail_frequency = False

    def move_to_position(self, target, *, position: int, action: str, reason: str):
        self.move_calls.append(
            {
                "target": target,
                "position": position,
                "action": action,
                "reason": reason,
            }
        )
        return QueuePositioningBatch(
            results=(
                CardPositioningResult(
                    label=target.label,
                    card_ids=target.card_ids,
                    action=action,
                    status="moved",
                    reason=reason,
                    current_ranks=(5,),
                    new_ranks=(position + 1,),
                    updated_due_count=1,
                ),
            )
        )

    def position_by_frequency(self, targets, *, action: str):
        target_list = list(targets)
        self.frequency_calls.append({"targets": target_list, "action": action})
        if self.fail_frequency:
            raise ConnectionResetError("private positioning detail")
        return QueuePositioningBatch(
            results=tuple(
                CardPositioningResult(
                    label=target.label,
                    card_ids=target.card_ids,
                    action=action,
                    status="moved",
                    reason="frequency rank",
                    current_ranks=(10,),
                    new_ranks=(index + 1,),
                    frequency=50 - index,
                    matched_term=target.fallback_terms[0]
                    if target.fallback_terms
                    else "",
                    updated_due_count=1,
                )
                for index, target in enumerate(target_list)
            )
        )


class FakeRepositorySessions:
    """Open a fixed repository for selective workflow tests."""

    def __init__(
        self,
        repository: AnkiNoteRepository,
        *,
        events: list[str] | None = None,
    ) -> None:
        self.repository = repository
        self.events = events
        self.open_count = 0

    @contextmanager
    def open(self):
        self.open_count += 1
        if self.events is not None:
            self.events.append("repository_open")
        yield self.repository


class FakePositioningServiceFactory:
    """Bind a fixed positioning service inside the repository session."""

    def __init__(self, service: FakePositioningService) -> None:
        self.service = service

    def create(self, _repository: AnkiNoteRepository) -> FakePositioningService:
        return self.service


class FakeAnkiClientFactory:
    """Factory returning one fake Anki client."""

    def __init__(
        self,
        *,
        existing_note_keys: tuple[str, ...] = (),
        cards_info_rows: tuple[dict, ...] = (),
    ) -> None:
        self.client = FakeAnkiClient(
            existing_note_keys=existing_note_keys,
            cards_info_rows=cards_info_rows,
        )

    def create(self) -> "FakeAnkiClient":
        return self.client


class FakeAnkiClient:
    """Minimal Anki client for unsplit upsert tests."""

    def __init__(
        self,
        *,
        existing_note_keys: tuple[str, ...] = (),
        cards_info_rows: tuple[dict, ...] = (),
    ) -> None:
        self.existing_note_keys = existing_note_keys
        self.cards_info_rows = cards_info_rows
        self.calls: list[tuple] = []
        self.fields_by_note: dict[int, dict[str, str]] = {
            100 + index: {"NoteKey": note_key}
            for index, note_key in enumerate(existing_note_keys)
        }
        self.tags_by_note: dict[int, list[str]] = {
            100 + index: [] for index, _note_key in enumerate(existing_note_keys)
        }
        self.model_by_note: dict[int, str] = {
            100 + index: "Chinese JSON Vocab+++"
            for index, _note_key in enumerate(existing_note_keys)
        }
        self.card_ids_by_note: dict[int, list[int]] = {
            100 + index: [200 + index]
            for index, _note_key in enumerate(existing_note_keys)
        }
        self.suspended_card_ids: set[int] = set()
        self.fail_update_note_fields = False
        self.fail_delete_notes = False
        self.fail_suspend_cards = False
        self.fail_remove_tags = False
        self.can_add_results: list[bool] | None = None
        self.pre_sync_error: Exception | None = None
        self.sync_full_calls = 0

    def ensure_ready(
        self, deck_name: str, model_name: str, required_fields=None
    ) -> None:
        self.calls.append(("ensure_ready", deck_name, model_name))

    def build_note_index(self, deck_name: str, model_name: str, note_key_field: str):
        self.calls.append(("build_note_index", deck_name, model_name, note_key_field))
        return {
            note_key: ExistingNote(
                note_id=100 + index,
                card_ids=list(self.card_ids_by_note.get(100 + index, [200 + index])),
            )
            for index, note_key in enumerate(self.existing_note_keys)
        }

    def invoke(self, action: str, params: dict | None = None):
        payload = params or {}
        self.calls.append(("invoke", action, payload))
        if action == "findNotes":
            query = str(payload.get("query") or "")
            if query.startswith("tag:"):
                tag = query.removeprefix("tag:")
                return [
                    note_id
                    for note_id, tags in self.tags_by_note.items()
                    if tag in tags
                ]
            tag_marker = 'tag:"'
            if tag_marker in query:
                tag = query.split(tag_marker, 1)[1].split('"', 1)[0]
                return [
                    note_id
                    for note_id, tags in self.tags_by_note.items()
                    if tag in tags
                ]
            if "NoteKey:" in query:
                for index, note_key in enumerate(self.existing_note_keys):
                    note_id = 100 + index
                    self.fields_by_note.setdefault(note_id, {})["NoteKey"] = note_key
                    self.tags_by_note.setdefault(note_id, [])
                    self.model_by_note.setdefault(
                        note_id,
                        "Chinese JSON Vocab+++",
                    )
                    self.card_ids_by_note.setdefault(note_id, [200 + index])
                return sorted(self.fields_by_note)
            return []
        if action == "notesInfo":
            return [
                {
                    "noteId": note_id,
                    "modelName": self.model_by_note.get(note_id, ""),
                    "fields": {
                        name: {"value": value}
                        for name, value in self.fields_by_note[note_id].items()
                    },
                    "tags": list(self.tags_by_note.get(note_id, [])),
                    "cards": list(self.card_ids_by_note.get(note_id, [])),
                }
                for note_id in payload.get("notes", [])
                if note_id in self.fields_by_note
            ]
        return None

    def can_add_notes(self, notes: list[dict]) -> list[bool]:
        self.calls.append(("can_add_notes", notes))
        if self.can_add_results is not None:
            return list(self.can_add_results)
        return [True for _note in notes]

    def add_notes(self, notes: list[dict]) -> list[int | None]:
        self.calls.append(("add_notes", notes))
        note_ids = [1000 + index for index, _note in enumerate(notes)]
        for note_id, note in zip(note_ids, notes, strict=True):
            self.fields_by_note[note_id] = dict(note.get("fields") or {})
            self.tags_by_note[note_id] = list(note.get("tags") or [])
            self.model_by_note[note_id] = str(note.get("modelName") or "")
            self.card_ids_by_note[note_id] = [200 + len(self.card_ids_by_note)]
        return note_ids

    def store_media_file(self, asset) -> None:
        self.calls.append(("store_media_file", asset))

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        if self.fail_update_note_fields:
            raise RuntimeError("updateNoteFields failed")
        self.fields_by_note[note_id] = dict(fields)
        self.calls.append(("update_note_fields", note_id, fields.get("NoteKey", "")))

    def note_card_ids(self, note_id: int) -> list[int]:
        self.calls.append(("note_card_ids", note_id))
        return list(self.card_ids_by_note[note_id])

    def suspend_cards(self, card_ids: list[int]) -> int:
        self.calls.append(("suspend_cards", tuple(card_ids)))
        if self.fail_suspend_cards:
            raise RuntimeError("suspend failed")
        self.suspended_card_ids.update(card_ids)
        return len(card_ids)

    def unsuspend_cards(self, card_ids: list[int]) -> int:
        self.calls.append(("unsuspend_cards", tuple(card_ids)))
        self.suspended_card_ids.difference_update(card_ids)
        return len(card_ids)

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]:
        self.calls.append(("are_cards_suspended", tuple(card_ids)))
        return {card_id: card_id in self.suspended_card_ids for card_id in card_ids}

    def delete_notes(self, note_ids: list[int]) -> None:
        self.calls.append(("delete_notes", tuple(note_ids)))
        if self.fail_delete_notes:
            raise RuntimeError("deleteNotes failed")
        for note_id in note_ids:
            self.fields_by_note.pop(note_id, None)
            self.tags_by_note.pop(note_id, None)
            self.model_by_note.pop(note_id, None)
            for card_id in self.card_ids_by_note.pop(note_id, []):
                self.suspended_card_ids.discard(card_id)

    def cards_info(self, card_ids: list[int]) -> list[dict]:
        self.calls.append(("cards_info", tuple(card_ids)))
        if self.cards_info_rows:
            return [dict(row) for row in self.cards_info_rows]
        return [
            {
                "cardId": card_id,
                "due": 100 + index,
                "queue": -1 if card_id in self.suspended_card_ids else 0,
                "type": 0,
                "reps": 0,
            }
            for index, card_id in enumerate(card_ids)
        ]

    def add_tags(self, note_id: int, tags) -> None:
        tag_list = list(tags)
        existing = self.tags_by_note.setdefault(note_id, [])
        existing.extend(tag for tag in tag_list if tag not in existing)
        self.calls.append(("add_tags", note_id, tuple(tag_list)))

    def remove_tags(self, note_ids, tags) -> None:
        if self.fail_remove_tags:
            raise RuntimeError("removeTags failed")
        note_id_list = list(note_ids)
        tag_list = list(tags)
        for note_id in note_id_list:
            existing = self.tags_by_note.setdefault(note_id, [])
            self.tags_by_note[note_id] = [
                tag for tag in existing if tag not in tag_list
            ]
        self.calls.append(("remove_tags", tuple(note_id_list), tuple(tag_list)))

    def change_deck(self, card_ids: list[int], deck_name: str) -> None:
        self.calls.append(("change_deck", tuple(card_ids), deck_name))

    def sync_full(self) -> None:
        self.sync_full_calls += 1
        self.calls.append(("sync_full",))
        if self.sync_full_calls == 1 and self.pre_sync_error is not None:
            raise self.pre_sync_error


class FakeAuditLogger:
    """No-op audit logger for repository tests."""

    def record(self, event_type, *, context, details=None) -> None:
        pass


def _ready_preview(workflow, term):
    """Persistence/UI fixtures explicitly request local state after the draft."""
    return replace(
        workflow.refresh_card_states(workflow.build_preview(term)),
        anki_account_binding="test-account-binding",
    )
