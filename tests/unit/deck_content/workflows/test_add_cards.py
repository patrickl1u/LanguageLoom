"""Tests for profile-scoped add-card workflow operations."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from anki_builder_app.libs.anki_connect import AnkiNoteRepository
from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
    JapaneseVocabTemplate,
)
from anki_builder_app.deck_content.models import (
    AltFormPatch,
    CardDueChange,
    CardPositioningResult,
    GeneratedNoteCandidate,
    QueuePositioningBatch,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
)
from anki_builder_app.deck_content.sense_split import (
    NOTE_KEY_SEPARATOR,
    build_base_note_key,
    build_sense_note_key,
)
from anki_builder_app.content.corpora.example_retrieval import (
    LATENCY_SYNC,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusExampleSourceRegistry,
    CorpusSourcePolicy,
)
from anki_builder_app.content.definition_lookup import DefinitionOverride
from anki_builder_app.content.examples import ExampleResult
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.content.llm.sense_fallback.models import (
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from anki_builder_app.deck_content.workflows.add_card_candidates import (
    _apply_sense_fallback,
    _example_data,
    build_candidates,
    build_candidates_from_bundles,
    build_candidates_for_term,
    redirect_patch,
    render_candidate_fields,
    synthesize_candidate_sentence_audio,
    synthesize_candidate_word_audio,
)
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleSourceRegistry,
    IndexedCorpusAddCardExampleProvider,
    LanguagePackAddCardExampleProvider,
    TatoebaAddCardExampleProvider,
    example_lookup_terms,
)
from anki_builder_app.deck_content.workflows.add_card_models import (
    DictionaryConfirmationRequired,
)
from anki_builder_app.deck_content.workflows.add_card_sources import SOURCE_MISSING
from anki_builder_app.deck_content.workflows.add_cards import upsert_candidates
from anki_builder_app.deck_content.workflows.note_lookup import find_canonical_notes
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    DictionarySuggestion,
    LanguageExample,
    PreparedSentenceAudioInput,
    GeneratedWordAudioInput,
    LanguagePack,
)
from anki_builder_app.languages.ja.language_pack import JapaneseLanguagePack
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource
from anki_builder_app.languages.ja.sources.labels import SOURCE_LEXICON
from anki_builder_app.study_profiles.models import StudyProfile
from tests.helpers.language_packs import japanese_language_pack
from tests.helpers.mutation_results import ImmediateMutationSyncCoordinator


TEST_MEDIA_DIR = Path("runtime/test/media")


class AddCardsExampleFlagTests(unittest.TestCase):
    """Verify add-card candidates preserve corpus example flags."""

    def test_candidate_fields_preserve_corpus_example_flag(self) -> None:
        fields = render_candidate_fields(
            primary="å‹žå‹•",
            secondary="åŠ³åŠ¨",
            pos_label="Noun",
            pronunciation="lÃ¡odÃ²ng",
            audio_field="[sound:word.mp3]",
            sentence_audio_field="[sound:sent.mp3]",
            final_example="example",
            example_translation="translation",
            example_source="corpus",
            example_flag="UNPC",
            defs=["labor"],
            definition_source="wiktionary",
            definition_flag=None,
            image_field="",
            usage_notes="",
            alt_forms_field="",
            source="",
            language_pack=FakeLanguagePack(),
            card_template=ChineseVocabTemplate(),
        )

        self.assertEqual(fields["ExampleSource"], "corpus")
        self.assertEqual(fields["ExampleFlag"], "UNPC")

    def test_candidate_fields_uses_supplied_language_pack(self) -> None:
        fields = render_candidate_fields(
            primary="trad",
            secondary="simp",
            pos_label="Noun",
            pronunciation="pin",
            audio_field="",
            sentence_audio_field="",
            final_example="",
            example_translation="",
            example_source="",
            example_flag="",
            defs=["definition"],
            definition_source="wiktionary",
            definition_flag=None,
            image_field="",
            usage_notes="",
            alt_forms_field="",
            source="",
            language_pack=FakeLanguagePack(),
            card_template=ChineseVocabTemplate(),
        )

        self.assertEqual(fields["CharBreakdown"], "breakdown:trad/simp")

    def test_bundle_override_changes_only_target_definition_provenance(self) -> None:
        bundles = [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("dictionary noun",),
                example_text="",
                pronunciation="noun-reading",
                source_url="https://example.invalid/noun",
            ),
            DictionaryBundle(
                part_of_speech_key="verb",
                part_of_speech_label="Verb",
                definitions=("dictionary verb",),
                example_text="",
                pronunciation="verb-reading",
                source_url="https://example.invalid/verb",
            ),
        ]
        example = LanguageExample(
            "corpus sentence",
            "corpus",
            "UNPC",
            "translation",
        )

        candidates = build_candidates_from_bundles(
            "term",
            "term",
            "",
            "term",
            [{"word": "term"}],
            bundles,
            (),
            "",
            [],
            {},
            123,
            None,
            language_pack=FakeLanguagePack(),
            card_template=ChineseVocabTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=FakeExampleProvider(example),
            sense_fallback_provider=FakeSenseFallbackProvider(),
            media_dir=TEST_MEDIA_DIR,
            bundle_definition_overrides={
                0: DefinitionOverride(
                    "1. portraiture; portrayal\n2) realistic representation",
                    source="custom",
                    definition_flag="reviewed",
                    part_of_speech="Verb",
                )
            },
        )

        noun, verb = candidates
        self.assertEqual(
            noun.fields["Definition"],
            "1. portraiture; portrayal<br>2. realistic representation",
        )
        self.assertEqual(noun.fields["DefinitionSource"], "custom")
        self.assertEqual(noun.fields["DefinitionFlag"], "reviewed")
        self.assertEqual(noun.fields["POS"], "Noun")
        self.assertEqual(noun.fields["Source"], "https://example.invalid/noun")
        self.assertEqual(noun.fields["ExampleSource"], "corpus")
        self.assertEqual(noun.fields["ExampleFlag"], "UNPC")
        self.assertEqual(verb.fields["Definition"], "1. dictionary verb")
        self.assertEqual(verb.fields["DefinitionSource"], "wiktionary")
        self.assertEqual(verb.fields["DefinitionFlag"], "")
        self.assertEqual(verb.fields["POS"], "Verb")
        self.assertEqual(verb.fields["Source"], "https://example.invalid/verb")
        self.assertEqual(verb.fields["ExampleSource"], "corpus")
        self.assertEqual(verb.fields["ExampleFlag"], "UNPC")

    def test_example_lookup_terms_uses_supplied_language_pack(self) -> None:
        self.assertEqual(
            example_lookup_terms("trad", "simp", "term", FakeLanguagePack()),
            ["term", "fake"],
        )

    def test_example_data_uses_supplied_example_provider(self) -> None:
        language_pack = FakeLanguagePack()
        example_provider = FakeExampleProvider(
            LanguageExample(
                "provider example",
                "provider-source",
                "provider-flag",
                "provider translation",
            )
        )

        result = _example_data(
            "trad",
            "simp",
            "term",
            "Verb",
            ("definition",),
            language_pack,
            example_provider=example_provider,
        )

        self.assertEqual(
            result,
            LanguageExample(
                "provider example",
                "provider-source",
                "provider-flag",
                "provider translation",
            ),
        )
        self.assertEqual(
            example_provider.calls,
            [
                (
                    "term",
                    "trad",
                    "simp",
                    "Verb",
                    ("definition",),
                    language_pack,
                )
            ],
        )

    def test_add_card_example_source_registry_uses_source_order(self) -> None:
        language_pack = FakeLanguagePack()
        missing_source = FakeAddCardExampleSourceProvider(None)
        matching_source = FakeAddCardExampleSourceProvider(
            LanguageExample(
                "registry example",
                "registry-source",
                "registry-flag",
                "registry translation",
            )
        )
        provider = AddCardExampleSourceRegistry((missing_source, matching_source))

        result = provider.find(
            term="term",
            primary="trad",
            secondary="simp",
            pos_label="Verb",
            definitions=("definition",),
            language_pack=language_pack,
        )

        self.assertEqual(
            result,
            LanguageExample(
                "registry example",
                "registry-source",
                "registry-flag",
                "registry translation",
            ),
        )
        self.assertEqual(
            missing_source.calls,
            [("term", "trad", "simp", "Verb", ("definition",), language_pack)],
        )
        self.assertEqual(
            matching_source.calls,
            [("term", "trad", "simp", "Verb", ("definition",), language_pack)],
        )

    def test_beginner_registry_prefers_a_fitting_later_source_but_keeps_fallback(self) -> None:
        hard = FakeAddCardExampleSourceProvider(LanguageExample("他雖然一直強調包容的重要性，卻始終無法接受那些與自己不同的意見。", "corpus"))
        easier = FakeAddCardExampleSourceProvider(
            LanguageExample("媽媽很包容孩子的錯誤。", "tatoeba")
        )
        kwargs = dict(
            term="包容", primary="包容", secondary="包容", pos_label="Verb",
            definitions=("acceptance",), language_pack=FakeLanguagePack(),
        )

        result = AddCardExampleSourceRegistry(
            (hard, easier), difficulty="beginner"
        ).find(**kwargs)
        fallback = AddCardExampleSourceRegistry(
            (hard,), difficulty="beginner"
        ).find(**kwargs)

        self.assertEqual(result, easier.result)
        self.assertEqual(fallback, hard.result)

    def test_beginner_indexed_lookup_reranks_a_wider_valid_corpus_window(self) -> None:
        hard = CorpusExampleCandidate(
            text="他雖然一直強調包容的重要性，卻始終無法接受那些與自己不同的意見。", translation="hard", source="UNPC", source_id="general",
            lookup_term="包容", example_source="corpus", example_flag="UNPC",
            source_type="sqlite_index", latency_class=LATENCY_SYNC,
        )
        easier = replace(hard, text="媽媽很包容孩子的錯誤。", translation="easier")
        corpus = FakeIndexedCorpusExampleProvider([hard, easier])
        registry = CorpusExampleSourceRegistry((CorpusSourcePolicy(
            source_id="general", display_label="General", source_type="sqlite_index",
            latency_class=LATENCY_SYNC, allowed_in_add_card_auto=True,
            allowed_in_edit_picker=True, requires_review_before_auto_apply=False,
        ),))
        frequencies = Mock()
        frequencies.frequencies.return_value = FrequencyLookupResult({}, "")
        provider = IndexedCorpusAddCardExampleProvider(
            corpus, registry, difficulty="beginner",
            readability_ranker=ChineseReadabilityRanker(frequencies),
        )

        result = provider.find(
            term="包容", primary="包容", secondary="包容", pos_label="Verb",
            definitions=("acceptance",), language_pack=FakeLanguagePack(),
        )

        self.assertEqual(result.text, easier.text)
        self.assertEqual(corpus.calls[0].max_results, 20)

    def test_language_pack_add_card_example_provider_uses_native_example_hook(
        self,
    ) -> None:
        class NativeExampleLanguagePack(FakeLanguagePack):
            def add_card_example(
                self,
                *,
                term: str,
                primary: str,
                secondary: str,
                pos_label: str,
                definitions: tuple[str, ...],
            ):
                self.example_call = (
                    term,
                    primary,
                    secondary,
                    pos_label,
                    definitions,
                )
                return LanguageExample(
                    text="native example",
                    source="native-source",
                    flag="native-flag",
                    translation="native translation",
                )

        language_pack = NativeExampleLanguagePack()
        provider = LanguagePackAddCardExampleProvider()

        result = provider.find(
            term="term",
            primary="primary",
            secondary="secondary",
            pos_label="Noun",
            definitions=("cat",),
            language_pack=language_pack,
        )

        self.assertEqual(
            result,
            LanguageExample(
                "native example",
                "native-source",
                "native-flag",
                "native translation",
            ),
        )
        self.assertEqual(
            language_pack.example_call,
            ("term", "primary", "secondary", "Noun", ("cat",)),
        )

    def test_tatoeba_add_card_example_provider_uses_content_provider(self) -> None:
        content_provider = FakeContentExampleProvider(
            ExampleResult(
                text="tatoeba example",
                source="tatoeba-source",
                flag="flag",
                translation="tatoeba translation",
            )
        )
        provider = TatoebaAddCardExampleProvider(content_provider)

        result = provider.find(
            term="term",
            primary="trad",
            secondary="simp",
            pos_label="Verb",
            definitions=("definition",),
            language_pack=FakeLanguagePack(),
        )

        self.assertEqual(
            result,
            LanguageExample(
                "tatoeba example",
                "tatoeba-source",
                "flag",
                "tatoeba translation",
            ),
        )
        self.assertEqual(content_provider.calls, [("term", "trad", "simp", "Verb")])

    def test_indexed_corpus_add_card_example_provider_uses_injected_provider(
        self,
    ) -> None:
        corpus_provider = FakeIndexedCorpusExampleProvider(
            [
                CorpusExampleCandidate(
                    text="corpus sentence",
                    translation="corpus translation",
                    source="UNPC",
                    source_id="general",
                    lookup_term="term",
                    example_source="corpus",
                    example_flag="UNPC",
                    source_type="sqlite_index",
                    latency_class=LATENCY_SYNC,
                )
            ]
        )
        language_pack = FakeLanguagePack()
        source_registry = CorpusExampleSourceRegistry(
            (
                CorpusSourcePolicy(
                    source_id="general",
                    display_label="General",
                    source_type="sqlite_index",
                    latency_class=LATENCY_SYNC,
                    allowed_in_add_card_auto=True,
                    allowed_in_edit_picker=True,
                    requires_review_before_auto_apply=False,
                ),
            )
        )
        provider = IndexedCorpusAddCardExampleProvider(corpus_provider, source_registry)

        result = provider.find(
            term="term",
            primary="trad",
            secondary="simp",
            pos_label="Verb",
            definitions=("definition",),
            language_pack=language_pack,
        )

        self.assertEqual(
            result,
            LanguageExample(
                "corpus sentence",
                "corpus",
                "UNPC",
                "corpus translation",
            ),
        )
        self.assertEqual(len(corpus_provider.calls), 1)
        query = corpus_provider.calls[0]
        self.assertEqual(query.terms, ("term", "fake"))
        self.assertEqual(query.pos, "Verb")
        self.assertEqual(query.enabled_source_ids, frozenset({"general"}))
        self.assertEqual(query.max_results, 1)
        self.assertEqual(query.log_prefix, "examples")

    def test_apply_sense_fallback_uses_supplied_sense_fallback_provider(self) -> None:
        generation = ExampleGenerationResult(
            status="ok",
            candidates=(LlmGeneratedExampleCandidate(zh="llm example"),),
        )
        judgement = ExampleJudgementResult(
            status="ok",
            row_decision="llm_review_candidate",
            candidates=(
                LlmJudgedExampleCandidate(
                    zh="llm example",
                    decision="review_candidate",
                    sense_match_score=0.9,
                    pos_match_score=0.9,
                    naturalness_score=0.9,
                    study_value_score=0.8,
                    ambiguity_score=0.1,
                ),
            ),
        )
        sense_fallback_provider = FakeSenseFallbackProvider(
            definition=DefinitionFallbackResult(
                status="ok", definition="llm definition"
            ),
            generation=generation,
            judgement=judgement,
        )

        defs, definition_source, example = (
            _apply_sense_fallback(
                "term",
                "trad",
                "simp",
                "Verb",
                "pin",
                [],
                "missing",
                None,
                sense_fallback_provider=sense_fallback_provider,
            )
        )

        self.assertEqual(defs, ["llm definition"])
        self.assertEqual(definition_source, "llm")
        self.assertEqual(
            example,
            LanguageExample(
                "llm example",
                "llm",
                "LLM-generated",
            ),
        )
        self.assertEqual(len(sense_fallback_provider.definition_calls), 1)
        definition_task = sense_fallback_provider.definition_calls[0]["task"]
        self.assertEqual(definition_task.term, "term")
        self.assertEqual(definition_task.primary, "trad")
        self.assertEqual(definition_task.secondary, "simp")
        self.assertEqual(definition_task.part_of_speech, "Verb")
        self.assertEqual(definition_task.current_definition_source, "missing")
        self.assertEqual(len(sense_fallback_provider.generation_calls), 1)
        example_task = sense_fallback_provider.generation_calls[0]["task"]
        self.assertEqual(example_task.definition, "1. llm definition")
        self.assertEqual(
            sense_fallback_provider.judgement_calls[0]["generation"], generation
        )

    def test_apply_sense_fallback_keeps_missing_example_when_judge_rejects(
        self,
    ) -> None:
        sense_fallback_provider = FakeSenseFallbackProvider(
            definition=DefinitionFallbackResult(
                status="ok", definition="llm definition"
            ),
            generation=ExampleGenerationResult(
                status="ok",
                candidates=(LlmGeneratedExampleCandidate(zh="bad example"),),
            ),
            judgement=ExampleJudgementResult(
                status="ok",
                row_decision="no_good_llm_candidate",
                candidates=(
                    LlmJudgedExampleCandidate(
                        zh="bad example",
                        decision="reject",
                        sense_match_score=0.1,
                        pos_match_score=0.1,
                        naturalness_score=0.7,
                        study_value_score=0.1,
                        ambiguity_score=0.9,
                    ),
                ),
            ),
        )

        defs, definition_source, example = (
            _apply_sense_fallback(
                "term",
                "trad",
                "simp",
                "Verb",
                "pin",
                [],
                "missing",
                None,
                sense_fallback_provider=sense_fallback_provider,
            )
        )

        self.assertEqual(defs, ["llm definition"])
        self.assertEqual(definition_source, "llm")
        self.assertIsNone(example)

    def test_candidate_audio_uses_supplied_audio_facade(self) -> None:
        audio_facade = FakeAudioFacade()

        result = synthesize_candidate_word_audio(
            "trad",
            "term",
            "pin",
            language_pack=FakeLanguagePack(),
            audio_facade=audio_facade,
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(result, ("word-field", None))
        self.assertEqual(
            audio_facade.calls,
            [("word", "trad", "pin", str(TEST_MEDIA_DIR), False)],
        )

    def test_sentence_audio_uses_supplied_audio_facade(self) -> None:
        audio_facade = FakeAudioFacade()

        result = synthesize_candidate_sentence_audio(
            "<b>example</b>",
            "",
            "term",
            "pin",
            language_pack=FakeLanguagePack(),
            audio_facade=audio_facade,
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(result, ("sentence-field", None))
        self.assertEqual(
            audio_facade.calls,
            [
                (
                    "sentence",
                    "plain:<b>example</b>",
                    "term",
                    "pin",
                    str(TEST_MEDIA_DIR / "sentences"),
                    False,
                ),
            ],
        )

    def test_upsert_candidates_accepts_generic_generated_candidate(self) -> None:
        client = FakeAddCardsClient()
        candidate = GeneratedNoteCandidate(
            term="raw-term",
            note_key="generic-key",
            fields={"NoteKey": "generic-key", "Front": "front"},
            tags=["generic"],
            media=[],
            display_label="Generic Card",
            detail_label="Generic Template",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["raw-term"], [candidate]),
        ):
            summary = upsert_candidates(
                "raw-term",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Generic::Deck",
                    model_name="Generic Model",
                    image_repository=FakeImageRepository(),
                ),
            )

        self.assertEqual(summary.added, 1)
        self.assertEqual(summary.messages, ["added Generic Card (Generic Template)"])
        can_add_payload = next(
            call[1][0] for call in client.calls if call[0] == "can_add_notes"
        )
        self.assertEqual(can_add_payload["fields"], candidate.fields)
        self.assertIn("generic", can_add_payload["tags"])
        self.assertFalse(
            any(tag.startswith("anki_builder_op_") for tag in can_add_payload["tags"])
        )

    def test_candidate_generation_finishes_before_anki_session_opens(self) -> None:
        client = FakeAddCardsClient()
        dependencies = _upsert_dependencies(
            client,
            image_repository=FakeImageRepository(),
        )
        sessions = dependencies["repository_sessions"]
        self.assertIsInstance(sessions, FakeRepositorySessions)
        candidate = _candidate()

        def build_without_session(*_args, **_kwargs):
            self.assertEqual(sessions.open_count, 0)
            return ["term"], [candidate]

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            side_effect=build_without_session,
        ):
            summary = upsert_candidates(
                "term",
                user_id=123,
                guild_id=456,
                **dependencies,
            )

        self.assertEqual(summary.added, 1)
        self.assertEqual(sessions.open_count, 1)

    def test_upsert_candidates_includes_pronunciation_in_result_messages(self) -> None:
        client = FakeAddCardsClient()
        candidate = GeneratedNoteCandidate(
            term="\u6e2c\u8a66",
            note_key="note-key",
            fields={
                "NoteKey": "note-key",
                "Traditional": "\u6e2c\u8a66",
                "AltForms": "",
            },
            tags=["anki_builder"],
            media=[],
            display_label="\u6e2c\u8a66",
            detail_label="Verb",
            pronunciation="ce4 shi4",
            pronunciation_label="Pinyin",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["\u6e2c\u8a66"], [candidate]),
        ):
            summary = upsert_candidates(
                "\u6e2c\u8a66",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Chinese::Selected",
                    model_name="Selected Model",
                    image_repository=FakeImageRepository(),
                ),
            )

        self.assertEqual(summary.added, 1)
        self.assertEqual(
            summary.messages, ["added \u6e2c\u8a66 (Verb; Pinyin: ce4 shi4)"]
        )

    def test_build_candidates_uses_supplied_image_repository(self) -> None:
        image_repository = FakeImageRepository({"term": "images/term.png"})
        example_provider = FakeExampleProvider()
        sense_fallback_provider = FakeSenseFallbackProvider()

        with patch(
            "anki_builder_app.deck_content.workflows.add_card_candidates.build_candidates_for_term",
            return_value=[],
        ) as build_for_term:
            parsed, candidates = build_candidates(
                "term",
                user_id=123,
                guild_id=456,
                image_repository=image_repository,
                language_pack=FakeLanguagePack(),
                card_template=ChineseVocabTemplate(),
                audio_facade=FakeAudioFacade(),
                max_terms_per_command=25,
                example_provider=example_provider,
                sense_fallback_provider=sense_fallback_provider,
                media_dir=TEST_MEDIA_DIR,
            )

        self.assertEqual(parsed, ["term"])
        self.assertEqual(candidates, [])
        self.assertEqual(image_repository.load_calls, 1)
        build_for_term.assert_called_once()
        self.assertEqual(
            build_for_term.call_args.kwargs["image_map"], {"term": "images/term.png"}
        )
        self.assertIs(
            build_for_term.call_args.kwargs["example_provider"], example_provider
        )
        self.assertIs(
            build_for_term.call_args.kwargs["sense_fallback_provider"],
            sense_fallback_provider,
        )
        self.assertEqual(build_for_term.call_args.kwargs["media_dir"], TEST_MEDIA_DIR)

    def test_batch_preflight_rejects_suggestions_before_image_or_candidate_work(
        self,
    ) -> None:
        class SuggestingLanguagePack(FakeLanguagePack):
            def __init__(self) -> None:
                self.lookup_calls: list[tuple[str, DictionaryLookupPolicy]] = []

            def dictionary_lookup(
                self,
                term: str,
                *,
                policy: DictionaryLookupPolicy,
            ) -> DictionaryLookupResult:
                self.lookup_calls.append((term, policy))
                if term == "spaced phrase":
                    return DictionaryLookupResult(
                        requested_term=term,
                        suggestion=DictionarySuggestion(
                            "spaced\u2014\u2014phrase",
                            ({"word": "spaced\u2014\u2014phrase"},),
                            "xiehouyu-separator",
                        ),
                    )
                return DictionaryLookupResult(requested_term=term)

        language_pack = SuggestingLanguagePack()
        image_repository = FakeImageRepository()

        with (
            self.assertRaisesRegex(
                DictionaryConfirmationRequired,
                "spaced phrase -> spaced\u2014\u2014phrase",
            ),
            patch(
                "anki_builder_app.deck_content.workflows.add_card_candidates.build_candidates_for_term"
            ) as build_for_term,
        ):
            build_candidates(
                "exact\nspaced phrase",
                user_id=123,
                guild_id=456,
                image_repository=image_repository,
                language_pack=language_pack,
                card_template=ChineseVocabTemplate(),
                audio_facade=FakeAudioFacade(),
                max_terms_per_command=25,
                example_provider=FakeExampleProvider(),
                sense_fallback_provider=FakeSenseFallbackProvider(),
                media_dir=TEST_MEDIA_DIR,
            )

        self.assertEqual(image_repository.load_calls, 0)
        build_for_term.assert_not_called()
        self.assertEqual(
            language_pack.lookup_calls,
            [
                ("exact", DictionaryLookupPolicy.INCLUDE_SUGGESTIONS),
                ("spaced phrase", DictionaryLookupPolicy.INCLUDE_SUGGESTIONS),
            ],
        )

    def test_build_candidates_for_term_uses_card_template_contract(self) -> None:
        class GeneratedCandidateTemplate(CardTemplate):
            def __init__(self) -> None:
                super().__init__(
                    template_id="generated-template",
                    required_fields=("Key", "Primary"),
                    note_key_field="Key",
                    lookup_fields=("Primary",),
                    edit_state_fields=EditStateFieldMap(primary="Primary"),
                )

            def render_candidate_fields(self, data):
                return {
                    "Key": f"generated:{data.primary}:{data.pronunciation}",
                    "Primary": data.primary,
                    "Breakdown": data.language_notes_html,
                    "DefinitionSource": data.definition_source,
                }

        class CandidateLanguagePack(FakeLanguagePack):
            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

        candidates = build_candidates_for_term(
            "term",
            DictionaryLookupResult(requested_term="term"),
            image_map={},
            user_id=123,
            guild_id=None,
            language_pack=CandidateLanguagePack(),
            card_template=GeneratedCandidateTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=FakeExampleProvider(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertIsInstance(candidate, GeneratedNoteCandidate)
        self.assertEqual(candidate.note_key, "generated:term:pron:term")
        self.assertEqual(candidate.fields["Key"], "generated:term:pron:term")
        self.assertEqual(candidate.fields["Primary"], "term")
        self.assertEqual(candidate.fields["Breakdown"], "breakdown:term/")
        self.assertEqual(candidate.fields["DefinitionSource"], SOURCE_MISSING)
        self.assertEqual(candidate.pronunciation, "pron:term")
        self.assertEqual(candidate.pronunciation_label, "Pronunciation")

    def test_redirect_patch_uses_only_explicit_canonical_evidence(self) -> None:
        self.assertEqual(
            redirect_patch(
                "variant",
                "variant",
                [],
                ["display-only"],
                ["configured-canonical"],
            ),
            AltFormPatch(
                term="variant",
                canonical_candidates=("configured-canonical",),
            ),
        )
        self.assertEqual(
            redirect_patch(
                "variant",
                "variant",
                [
                    {
                        "senses": [
                            {
                                "glosses": [
                                    "Alternative form of definition-canonical"
                                ]
                            }
                        ]
                    }
                ],
                ["display-only"],
                [],
            ),
            AltFormPatch(
                term="variant",
                canonical_candidates=("definition-canonical",),
            ),
        )
        redirect_entry = {"pos": "soft-redirect", "redirects": ["canonical"]}
        self.assertEqual(
            redirect_patch(
                "variant",
                "primary-canonical",
                [redirect_entry],
                ["display-only"],
                [],
            ),
            AltFormPatch(
                term="variant",
                canonical_candidates=("primary-canonical",),
            ),
        )
        self.assertEqual(
            redirect_patch(
                "variant",
                "variant",
                [redirect_entry],
                ["alternate-canonical"],
                [],
            ),
            AltFormPatch(
                term="variant",
                canonical_candidates=("alternate-canonical",),
            ),
        )

    def test_build_candidates_for_term_uses_language_pack_dictionary_bundles(
        self,
    ) -> None:
        class BundleLanguagePack(FakeLanguagePack):
            def __init__(self) -> None:
                self.bundle_calls = []

            def dictionary_seed(
                self,
                primary: str,
                secondary: str,
                term: str,
                part_of_speech_label: str = "",
            ) -> DictionarySeed:
                return DictionarySeed(
                    definitions=("fallback definition",),
                    pronunciation="fallback-pron",
                    part_of_speech_label=part_of_speech_label,
                )

            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

            def dictionary_bundles(
                self,
                entry_rows: list[dict],
                term: str,
                primary: str,
                secondary: str,
                matched_term: str,
                seed: DictionarySeed,
            ) -> list[DictionaryBundle]:
                self.bundle_calls.append(
                    (
                        entry_rows,
                        term,
                        primary,
                        secondary,
                        matched_term,
                        seed,
                    )
                )
                return [
                    DictionaryBundle(
                        part_of_speech_key="verb",
                        part_of_speech_label="Verb",
                        definitions=("bundle definition",),
                        example_text="",
                        pronunciation="bundle-pron",
                        source_url="https://example.invalid/source",
                        entries=(),
                    )
                ]

        language_pack = BundleLanguagePack()
        candidates = build_candidates_for_term(
            "term",
            DictionaryLookupResult(requested_term="term"),
            image_map={},
            user_id=123,
            guild_id=None,
            language_pack=language_pack,
            card_template=ChineseVocabTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=FakeExampleProvider(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(
            language_pack.bundle_calls,
            [
                (
                    [],
                    "term",
                    "term",
                    "",
                    "term",
                    DictionarySeed(
                        definitions=("fallback definition",),
                        pronunciation="fallback-pron",
                    ),
                )
            ],
        )
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertIsInstance(candidate, GeneratedNoteCandidate)
        self.assertEqual(candidate.fields["Definition"], "1. bundle definition")
        self.assertEqual(candidate.fields["DefinitionSource"], "wiktionary")
        self.assertEqual(candidate.fields["Pinyin"], "bundle-pron")
        self.assertEqual(candidate.pronunciation, "bundle-pron")
        self.assertEqual(candidate.pronunciation_label, "Pinyin")

    def test_build_candidates_for_japanese_term_populates_example_and_sentence_audio(
        self,
    ) -> None:
        language_pack = japanese_language_pack()
        entry = {
            "expression": "\u732b",
            "kana": "\u306d\u3053",
            "pos": "Noun",
            "pos_key": "noun",
            "definitions": ["cat"],
            "alt_forms": ["\u30cd\u30b3"],
            "example": "\u732b\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002",
            "translation": "The cat is sleeping.",
            "_source": SOURCE_LEXICON,
        }
        example_provider = AddCardExampleSourceRegistry(
            (LanguagePackAddCardExampleProvider(),)
        )

        candidates = build_candidates_for_term(
            "\u732b",
            DictionaryLookupResult(
                requested_term="\u732b",
                match=DictionaryMatch("\u732b", (entry,), "exact"),
            ),
            image_map={},
            user_id=123,
            guild_id=None,
            language_pack=language_pack,
            card_template=JapaneseVocabTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=example_provider,
            sense_fallback_provider=FakeSenseFallbackProvider(),
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertIsInstance(candidate, GeneratedNoteCandidate)
        self.assertEqual(candidate.fields["Expression"], "\u732b")
        self.assertEqual(candidate.fields["Kana"], "\u306d\u3053")
        self.assertEqual(candidate.fields["POS"], "Noun")
        self.assertEqual(candidate.fields["Definition"], "1. cat")
        self.assertEqual(candidate.fields["ExampleSource"], SOURCE_LEXICON)
        self.assertEqual(
            candidate.fields["ExampleTranslation"],
            "The cat is sleeping.",
        )
        self.assertIn("\u732b", candidate.fields["ExampleFrag"])
        self.assertEqual(candidate.fields["AltForms"], "\u306d\u3053  /  \u30cd\u30b3")
        self.assertEqual(candidate.fields["Audio"], "word-field")
        self.assertEqual(candidate.fields["SentenceAudio"], "sentence-field")
        self.assertIn("has-sentence-audio", candidate.tags)

    def test_build_candidates_for_japanese_phrase_preserves_expression_identity(
        self,
    ) -> None:
        phrase = "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c"
        unrelated_entry = SimpleNamespace(
            idseq=1,
            kanji_forms=[SimpleNamespace(text="\u4e5d", pri=[])],
            kana_forms=[SimpleNamespace(text="\u304d\u3085\u3046")],
            senses=[
                SimpleNamespace(
                    pos=["numeric"],
                    gloss=[SimpleNamespace(text="nine")],
                )
            ],
        )
        jmdict_client = Mock(
            lookup=Mock(
                return_value=SimpleNamespace(entries=[unrelated_entry])
            )
        )
        jmdict_factory = Mock()
        jmdict_factory.create.return_value = jmdict_client
        kaikki_source = Mock(spec=JapaneseKaikkiSource)
        kaikki_source.fetch_entries.return_value = []
        language_pack = JapaneseLanguagePack(
            kaikki_source,
            JapaneseJmDictSource(jmdict_factory),
        )
        dictionary_lookup = language_pack.dictionary_lookup(
            phrase,
            policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
        )

        candidates = build_candidates_for_term(
            phrase,
            dictionary_lookup,
            image_map={},
            user_id=123,
            guild_id=None,
            language_pack=language_pack,
            card_template=JapaneseVocabTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=FakeExampleProvider(),
            sense_fallback_provider=FakeSenseFallbackProvider(),
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertIsInstance(candidate, GeneratedNoteCandidate)
        assert isinstance(candidate, GeneratedNoteCandidate)
        self.assertEqual(candidate.term, phrase)
        self.assertEqual(candidate.fields["Expression"], phrase)
        self.assertEqual(
            candidate.fields["Kana"],
            "\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044",
        )
        self.assertEqual(candidate.fields["POS"], "Expression")
        self.assertEqual(
            candidate.note_key,
            NOTE_KEY_SEPARATOR.join(
                [
                    "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
                    "\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044",
                    "expression",
                    "\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044",
                ]
            ),
        )
        self.assertNotEqual(candidate.fields["Expression"], "\u4e16\u754c")
        self.assertNotEqual(candidate.fields["Expression"], "\u4e5d")
        jmdict_client.lookup.assert_called_once_with(phrase)

    def test_build_candidates_for_term_applies_sense_fallback_to_missing_fields(
        self,
    ) -> None:
        class MissingFieldsLanguagePack(FakeLanguagePack):
            def alternate_forms(
                self, term: str, primary: str, secondary: str
            ) -> list[str]:
                return []

        generation = ExampleGenerationResult(
            status="ok",
            candidates=(LlmGeneratedExampleCandidate(zh="fallback example"),),
        )
        judgement = ExampleJudgementResult(
            status="ok",
            row_decision="llm_review_candidate",
            candidates=(
                LlmJudgedExampleCandidate(
                    zh="fallback example",
                    decision="review_candidate",
                    sense_match_score=0.9,
                    pos_match_score=0.9,
                    naturalness_score=0.9,
                    study_value_score=0.8,
                    ambiguity_score=0.1,
                ),
            ),
        )
        sense_fallback_provider = FakeSenseFallbackProvider(
            definition=DefinitionFallbackResult(
                status="ok", definition="fallback definition"
            ),
            generation=generation,
            judgement=judgement,
        )

        candidates = build_candidates_for_term(
            "term",
            DictionaryLookupResult(requested_term="term"),
            image_map={},
            user_id=123,
            guild_id=None,
            language_pack=MissingFieldsLanguagePack(),
            card_template=ChineseVocabTemplate(),
            audio_facade=FakeAudioFacade(),
            example_provider=FakeExampleProvider(),
            sense_fallback_provider=sense_fallback_provider,
            media_dir=TEST_MEDIA_DIR,
        )

        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertIsInstance(candidate, GeneratedNoteCandidate)
        self.assertEqual(candidate.fields["Definition"], "1. fallback definition")
        self.assertEqual(candidate.fields["DefinitionSource"], "llm")
        self.assertEqual(candidate.fields["DefinitionFlag"], "LLM-generated")
        self.assertEqual(
            candidate.fields["ExampleFrag"], "formatted:fallback example:term:"
        )
        self.assertEqual(candidate.fields["ExampleSource"], "llm")
        self.assertEqual(candidate.fields["ExampleFlag"], "LLM-generated")
        self.assertEqual(len(sense_fallback_provider.definition_calls), 1)
        self.assertEqual(len(sense_fallback_provider.generation_calls), 1)
        self.assertEqual(len(sense_fallback_provider.judgement_calls), 1)

    def test_find_canonical_notes_uses_injected_profile_lookup(self) -> None:
        client = FakeAddCardsClient()
        repository = AnkiNoteRepository(
            profile=StudyProfile(
                profile_id="profile-canonical",
                display_name="Profile Canonical",
                anki_runtime_id="primary",
                deck_name="Chinese::Canonical",
                model_name="Profile Model",
            ),
            client=client,
            required_fields=ChineseVocabTemplate().required_fields,
            note_key_field=ChineseVocabTemplate().note_key_field,
            audit_logger=FakeAuditLogger(),
            audit_context=AuditContext(operation_id="test-operation", profile_id="profile-canonical", actor_user_id=123),
            operation_id="add-cards-test",
        )
        card_template = ChineseVocabTemplate()
        language_pack = FakeLanguagePack()
        sentinel_note = object()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )

        with patch(
            "anki_builder_app.deck_content.workflows.note_lookup.find_notes_by_lookup_term",
            return_value=[sentinel_note],
        ) as find_notes:
            canonical, notes = find_canonical_notes(
                patch_candidate.canonical_candidates,
                repository=repository,
                card_template=card_template,
                language_pack=language_pack,
            )

        self.assertEqual(canonical, "canonical")
        self.assertEqual(notes, [sentinel_note])
        find_notes.assert_called_once_with(
            "canonical",
            repository=repository,
            card_template=card_template,
            language_pack=language_pack,
        )

    def test_find_canonical_notes_retries_language_pack_canonical_term(self) -> None:
        client = FakeAddCardsClient()
        repository = AnkiNoteRepository(
            profile=StudyProfile(
                profile_id="profile-canonical",
                display_name="Profile Canonical",
                anki_runtime_id="primary",
                deck_name="Chinese::Canonical",
                model_name="Profile Model",
            ),
            client=client,
            required_fields=ChineseVocabTemplate().required_fields,
            note_key_field=ChineseVocabTemplate().note_key_field,
            audit_logger=FakeAuditLogger(),
            audit_context=AuditContext(operation_id="test-operation", profile_id="profile-canonical", actor_user_id=123),
            operation_id="add-cards-test",
        )
        card_template = ChineseVocabTemplate()
        language_pack = FakeLanguagePack()
        sentinel_note = object()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("raw-canonical",),
        )

        with patch(
            "anki_builder_app.deck_content.workflows.note_lookup.find_notes_by_lookup_term",
            side_effect=[[], [sentinel_note]],
        ) as find_notes:
            canonical, notes = find_canonical_notes(
                patch_candidate.canonical_candidates,
                repository=repository,
                card_template=card_template,
                language_pack=language_pack,
            )

        self.assertEqual(canonical, "canonical:raw-canonical")
        self.assertEqual(notes, [sentinel_note])
        self.assertEqual(
            find_notes.call_args_list,
            [
                call(
                    "raw-canonical",
                    repository=repository,
                    card_template=card_template,
                    language_pack=language_pack,
                ),
                call(
                    "canonical:raw-canonical",
                    repository=repository,
                    card_template=card_template,
                    language_pack=language_pack,
                ),
            ],
        )

    def test_find_canonical_notes_uses_repository_profile_lookup(self) -> None:
        client = FakeAddCardsClient()
        profile = StudyProfile(
            profile_id="profile-canonical",
            display_name="Profile Canonical",
            anki_runtime_id="primary",
            deck_name="Chinese::Canonical",
            model_name="Profile Model",
        )
        repository = AnkiNoteRepository(
            profile=profile,
            client=client,
            required_fields=ChineseVocabTemplate().required_fields,
            note_key_field=ChineseVocabTemplate().note_key_field,
            audit_logger=FakeAuditLogger(),
            audit_context=AuditContext(operation_id="test-operation", profile_id=profile.profile_id, actor_user_id=123),
            operation_id="add-cards-test",
        )
        card_template = ChineseVocabTemplate()
        language_pack = FakeLanguagePack()
        sentinel_note = object()
        patch_candidate = AltFormPatch(
            term="variant",
            canonical_candidates=("canonical",),
        )

        with patch(
            "anki_builder_app.deck_content.workflows.note_lookup.find_notes_by_lookup_term",
            return_value=[sentinel_note],
        ) as find_notes:
            canonical, notes = find_canonical_notes(
                patch_candidate.canonical_candidates,
                repository=repository,
                card_template=card_template,
                language_pack=language_pack,
            )

        self.assertEqual(canonical, "canonical")
        self.assertEqual(notes, [sentinel_note])
        find_notes.assert_called_once_with(
            "canonical",
            repository=repository,
            card_template=card_template,
            language_pack=language_pack,
        )

    def test_upsert_candidates_uses_injected_repository_deck_and_model(self) -> None:
        client = FakeAddCardsClient()
        candidate = _candidate()
        positioning_service = FakePositioningService()

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["term"], [candidate]),
        ):
            summary = upsert_candidates(
                "term",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Chinese::Selected",
                    model_name="Selected Model",
                    image_repository=FakeImageRepository(),
                    positioning_service=positioning_service,
                ),
            )

        self.assertEqual(summary.added, 1)
        self.assertEqual(summary.updated, 0)
        self.assertEqual(len(positioning_service.frequency_calls), 1)
        positioned_targets = positioning_service.frequency_calls[0]["targets"]
        self.assertEqual(positioned_targets[0].card_ids, (11000,))
        self.assertEqual(summary.positioning_results[0].reason, "frequency rank")
        self.assertIsNotNone(summary.undo_receipt)
        self.assertEqual(summary.undo_receipt.profile_id, "profile-upsert")
        self.assertEqual(summary.undo_receipt.created_notes[0].note_id, 1000)
        self.assertEqual(summary.undo_receipt.created_notes[0].card_ids, (11000,))
        self.assertEqual(
            summary.undo_receipt.due_changes,
            (CardDueChange(card_id=11000, before=10, after=0),),
        )
        self.assertEqual(
            client.calls[0], ("invoke", "sync", {})
        )
        self.assertEqual(
            client.calls[1], ("ensure_ready", "Chinese::Selected", "Selected Model")
        )
        self.assertEqual(client.calls[2][:2], ("invoke", "findNotes"))
        lookup_query = client.calls[2][2]["query"]
        self.assertIn('deck:"Chinese::Selected"', lookup_query)
        self.assertIn('note:"Selected Model"', lookup_query)
        self.assertIn('NoteKey:"re:^note', lookup_query)
        self.assertIn('key\u241fs.*$"', lookup_query)
        can_add_payload = next(
            call[1][0] for call in client.calls if call[0] == "can_add_notes"
        )
        self.assertEqual(can_add_payload["deckName"], "Chinese::Selected")
        self.assertEqual(can_add_payload["modelName"], "Selected Model")
        self.assertEqual(client.calls[-1], ("invoke", "sync", {}))

    def test_upsert_candidates_moves_existing_cards_to_profile_deck(self) -> None:
        client = FakeAddCardsClient(existing_note_key="note-key")
        candidate = _candidate()
        positioning_service = FakePositioningService()

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["term"], [candidate]),
        ):
            summary = upsert_candidates(
                "term",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Chinese::Selected",
                    model_name="Selected Model",
                    image_repository=FakeImageRepository(),
                    positioning_service=positioning_service,
                ),
            )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        self.assertIsNone(summary.undo_receipt)
        self.assertIn(("change_deck", [201], "Chinese::Selected"), client.calls)
        self.assertEqual(len(positioning_service.move_calls), 1)
        self.assertEqual(positioning_service.move_calls[0]["position"], 0)
        self.assertEqual(summary.positioning_results[0].action, "re-added")

    def test_upsert_candidates_rejects_split_family_before_any_write(self) -> None:
        base_key = build_base_note_key(
            trad="\u6e2c\u8a66",
            simp="\u6d4b\u8bd5",
            pos_key="verb",
            pinyin="ce4 shi4",
        )
        client = FakeAddCardsClient(
            existing_note_key=build_sense_note_key(base_key, 1),
        )
        conflicting = GeneratedNoteCandidate(
            term="\u6e2c\u8a66",
            note_key=base_key,
            fields={"NoteKey": base_key, "Traditional": "\u6e2c\u8a66", "AltForms": ""},
            tags=["anki_builder"],
            media=[],
            display_label="\u6e2c\u8a66",
            detail_label="Verb",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["safe", "\u6e2c\u8a66"], [_candidate(), conflicting]),
        ):
            with self.assertRaisesRegex(ValueError, "sense-split cards already exist"):
                upsert_candidates(
                    "safe\n\u6e2c\u8a66",
                    user_id=123,
                    guild_id=456,
                    **_upsert_dependencies(
                        client,
                        deck_name="Chinese::Selected",
                        model_name="Selected Model",
                        image_repository=FakeImageRepository(),
                    ),
                )

        self.assertFalse(
            any(
                call[0]
                in {"store_media_file", "add_notes", "update_note_fields"}
                for call in client.calls
            )
        )
        self.assertEqual(client.calls[0], ("invoke", "sync", {}))

    def test_existing_card_upsert_uses_template_alt_forms_field(self) -> None:
        client = FakeAddCardsClient(
            existing_note_key="note-key",
            note_fields={"Variants": {"value": "old-form"}},
        )
        template = ChineseVocabTemplate()
        object.__setattr__(template, "alt_forms_field", "Variants")
        candidate = GeneratedNoteCandidate(
            term="variant",
            note_key="note-key",
            fields={
                "NoteKey": "note-key",
                "Traditional": "canonical",
                "Variants": "fresh-form",
            },
            tags=["anki_builder"],
            media=[],
            display_label="canonical",
            detail_label="Verb",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["variant"], [candidate]),
        ):
            summary = upsert_candidates(
                "variant",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Chinese::Selected",
                    model_name="Selected Model",
                    card_template=template,
                    image_repository=FakeImageRepository(),
                ),
            )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        update_call = next(
            call for call in client.calls if call[0] == "update_note_fields"
        )
        updated_fields = update_call[2]
        self.assertEqual(
            updated_fields["Variants"], "old-form  /  variant  /  fresh-form"
        )
        self.assertNotIn("AltForms", updated_fields)

    def test_existing_generic_candidate_skips_missing_alt_forms_field(self) -> None:
        client = FakeAddCardsClient(existing_note_key="generic-key")
        template = ChineseVocabTemplate()
        object.__setattr__(template, "alt_forms_field", None)
        candidate = GeneratedNoteCandidate(
            term="raw-term",
            note_key="generic-key",
            fields={"NoteKey": "generic-key", "Front": "front"},
            tags=["generic"],
            media=[],
            display_label="Generic Card",
            detail_label="Generic Template",
        )

        with patch(
            "anki_builder_app.deck_content.workflows.add_cards.build_candidates",
            return_value=(["raw-term"], [candidate]),
        ):
            summary = upsert_candidates(
                "raw-term",
                user_id=123,
                guild_id=456,
                **_upsert_dependencies(
                    client,
                    deck_name="Generic::Deck",
                    model_name="Generic Model",
                    card_template=template,
                    image_repository=FakeImageRepository(),
                ),
            )

        self.assertEqual(summary.added, 0)
        self.assertEqual(summary.updated, 1)
        self.assertEqual(
            client.calls.count(("invoke", "notesInfo", {"notes": [101]})),
            1,
        )
        update_call = next(
            call for call in client.calls if call[0] == "update_note_fields"
        )
        self.assertEqual(update_call[2], candidate.fields)


class FakeAudioFacade:
    """Minimal audio facade fake for add-card synthesis tests."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def synthesize_word(
        self,
        trad: str,
        pinyin: str = "",
        output_dir: str = "media",
        force_refresh: bool = False,
    ) -> tuple[str, None]:
        self.calls.append(("word", trad, pinyin, output_dir, force_refresh))
        return "word-field", None

    def strip_html_for_tts(self, text: str) -> str:
        self.calls.append(("strip", text))
        return f"stripped:{text}"

    def synthesize_sentence(
        self,
        sentence: str,
        term: str,
        pinyin: str,
        output_dir: str,
        force_refresh: bool = False,
    ) -> tuple[str, None]:
        self.calls.append(
            ("sentence", sentence, term, pinyin, output_dir, force_refresh)
        )
        return "sentence-field", None


class FakeIndexedCorpusExampleProvider:
    """Minimal indexed corpus example provider fake."""

    def __init__(self, result: list[CorpusExampleCandidate] | None = None) -> None:
        self.result = result or []
        self.calls: list[CorpusExampleQuery] = []

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        return ()

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        self.calls.append(query)
        candidates = (
            self.result[: query.max_results]
            if query.max_results is not None
            else self.result
        )
        return CorpusExampleLookupResult(tuple(candidates), ())


class FakeAddCardExampleSourceProvider:
    """Minimal add-card example source fake."""

    def __init__(self, result: LanguageExample | None = None) -> None:
        self.result = result
        self.calls: list[tuple] = []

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
            (
                term,
                primary,
                secondary,
                pos_label,
                definitions,
                language_pack,
            )
        )
        return self.result


class FakeContentExampleProvider:
    """Minimal reusable content example provider fake."""

    def __init__(self, result: ExampleResult | None = None) -> None:
        self.result = result
        self.calls: list[tuple] = []

    def find(
        self, *, term: str, primary: str, secondary: str, pos: str
    ) -> ExampleResult | None:
        self.calls.append((term, primary, secondary, pos))
        return self.result


class FakeExampleProvider:
    """Minimal add-card example provider fake."""

    def __init__(self, result: LanguageExample | None = None) -> None:
        self.result = result
        self.calls: list[tuple] = []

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
            (
                term,
                primary,
                secondary,
                pos_label,
                definitions,
                language_pack,
            )
        )
        return self.result


class FakeSenseFallbackProvider:
    """Minimal sense fallback provider fake."""

    def __init__(
        self,
        *,
        definition: DefinitionFallbackResult | None = None,
        generation: ExampleGenerationResult | None = None,
        judgement: ExampleJudgementResult | None = None,
    ) -> None:
        self.definition = definition or DefinitionFallbackResult(status="disabled")
        self.generation = generation or ExampleGenerationResult(status="disabled")
        self.judgement = judgement or ExampleJudgementResult(status="disabled")
        self.definition_calls: list[dict[str, object]] = []
        self.generation_calls: list[dict[str, object]] = []
        self.judgement_calls: list[dict[str, object]] = []

    def generate_definition(
        self, task, *, deadline_monotonic=None
    ) -> DefinitionFallbackResult:
        self.definition_calls.append(
            {"task": task, "deadline_monotonic": deadline_monotonic}
        )
        return self.definition

    def generate_examples(
        self, task, *, candidate_count=4, deadline_monotonic=None
    ) -> ExampleGenerationResult:
        self.generation_calls.append(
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
        self.judgement_calls.append(
            {
                "task": task,
                "generation": generation,
                "deadline_monotonic": deadline_monotonic,
            }
        )
        return self.judgement


class FakeImageRepository:
    """Minimal image map repository fake for add-card workflow tests."""

    def __init__(self, image_map: dict[str, str] | None = None) -> None:
        self.image_map = image_map or {}
        self.load_calls = 0

    def load(self) -> dict[str, str]:
        self.load_calls += 1
        return self.image_map


class FakeRepositorySessions:
    """Open a fixed repository through the production session boundary."""

    def __init__(self, repository: AnkiNoteRepository) -> None:
        self.repository = repository
        self.open_count = 0

    @contextmanager
    def open(self):
        self.open_count += 1
        yield self.repository


class FakePositioningServiceFactory:
    """Bind a fixed positioning fake to the active repository."""

    def __init__(self, service: "FakePositioningService") -> None:
        self.service = service
        self.repositories: list[AnkiNoteRepository] = []

    def create(self, repository: AnkiNoteRepository) -> "FakePositioningService":
        self.repositories.append(repository)
        return self.service


class FakeAuditLogger:
    """Recording audit logger for repository-backed add-card tests."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, event_type, *, context, details=None) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "context": context,
                "details": dict(details or {}),
            }
        )


class FakeAddCardsClient:
    """Minimal Anki client fake for add-card upsert tests."""

    def __init__(
        self,
        existing_note_key: str | None = None,
        note_fields: dict[str, object] | None = None,
    ) -> None:
        self.existing_note_key = existing_note_key
        self.note_fields = note_fields or {"AltForms": {"value": ""}}
        self.calls: list[tuple] = []
        self.added_notes: dict[int, dict] = {}

    def ensure_ready(
        self, deck_name: str, model_name: str, required_fields=None
    ) -> None:
        self.calls.append(("ensure_ready", deck_name, model_name))

    def build_note_index(self, deck_name: str, model_name: str, note_key_field: str):
        self.calls.append(("build_note_index", deck_name, model_name, note_key_field))
        if self.existing_note_key:
            from anki_builder_app.libs.anki_connect.models import ExistingNote

            return {self.existing_note_key: ExistingNote(note_id=101, card_ids=[201])}
        return {}

    def invoke(self, action: str, params: dict | None = None):
        payload = params or {}
        self.calls.append(("invoke", action, payload))
        if action == "findNotes":
            query = str(payload.get("query") or "")
            if query.startswith("tag:"):
                tag = query.removeprefix("tag:")
                return [
                    note_id
                    for note_id, note in self.added_notes.items()
                    if tag in note["tags"]
                ]
            if "NoteKey:" in query and self.existing_note_key:
                return [101]
            return []
        if action == "notesInfo":
            rows = []
            for note_id in payload.get("notes", []):
                added = self.added_notes.get(note_id)
                if added is not None:
                    rows.append(
                        {
                            "noteId": note_id,
                            "modelName": added["modelName"],
                            "fields": {
                                name: {"value": value}
                                for name, value in added["fields"].items()
                            },
                            "tags": list(added["tags"]),
                            "cards": [note_id + 10000],
                        }
                    )
                elif note_id == 101 and self.existing_note_key:
                    rows.append(
                        {
                            "noteId": 101,
                            "fields": {
                                "NoteKey": {"value": self.existing_note_key},
                                **self.note_fields,
                            },
                            "tags": [],
                            "cards": [201],
                        }
                    )
            return rows
        return None

    def can_add_notes(self, notes: list[dict]) -> list[bool]:
        self.calls.append(("can_add_notes", notes))
        return [True for _ in notes]

    def add_notes(self, notes: list[dict]) -> list[int | None]:
        self.calls.append(("add_notes", notes))
        note_ids = [1000 + index for index, _note in enumerate(notes)]
        for note_id, note in zip(note_ids, notes, strict=True):
            self.added_notes[note_id] = {
                "modelName": note.get("modelName", ""),
                "fields": dict(note.get("fields") or {}),
                "tags": list(note.get("tags") or []),
            }
        return note_ids

    def note_card_ids(self, note_id: int) -> list[int]:
        self.calls.append(("note_card_ids", note_id))
        return [note_id + 10000]

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        self.calls.append(("update_note_fields", note_id, fields))
        if note_id in self.added_notes:
            self.added_notes[note_id]["fields"].update(fields)

    def add_tags(self, note_id: int, tags: list[str]) -> None:
        self.calls.append(("add_tags", note_id, tags))
        if note_id in self.added_notes:
            existing = self.added_notes[note_id]["tags"]
            existing.extend(tag for tag in tags if tag not in existing)

    def change_deck(self, card_ids: list[int], deck_name: str) -> None:
        self.calls.append(("change_deck", card_ids, deck_name))

    def store_media_file(self, asset) -> None:
        self.calls.append(("store_media_file", asset))

    def sync_full(self) -> None:
        self.invoke("sync")


class FakePositioningService:
    """Record positioning requests from upsert workflow tests."""

    def __init__(self) -> None:
        self.move_calls: list[dict[str, object]] = []
        self.frequency_calls: list[dict[str, object]] = []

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
                    current_ranks=(8,),
                    new_ranks=(position + 1,),
                    updated_due_count=2,
                ),
            )
        )

    def position_by_frequency(self, targets, *, action: str):
        target_list = list(targets)
        self.frequency_calls.append({"targets": target_list, "action": action})
        return QueuePositioningBatch(
            results=tuple(
                CardPositioningResult(
                    label=target.label,
                    card_ids=target.card_ids,
                    action=action,
                    status="moved",
                    reason="frequency rank",
                    current_ranks=(11,),
                    new_ranks=(index + 1,),
                    frequency=100 - index,
                    matched_term=target.fallback_terms[0]
                    if target.fallback_terms
                    else "",
                    updated_due_count=1,
                )
                for index, target in enumerate(target_list)
            ),
            due_changes=tuple(
                CardDueChange(
                    card_id=target.card_ids[0],
                    before=10 + index,
                    after=index,
                )
                for index, target in enumerate(target_list)
                if target.card_ids
            ),
        )


def _candidate() -> GeneratedNoteCandidate:
    return GeneratedNoteCandidate(
        term="測試",
        note_key="note-key",
        fields={"NoteKey": "note-key", "Traditional": "測試", "AltForms": ""},
        tags=["anki_builder"],
        media=[],
        display_label="測試",
        detail_label="Verb",
    )


class FakeLanguagePack(LanguagePack):
    """Minimal language pack fake for add-card helper tests."""

    pack_id = "fake"

    def lookup_terms(self, word: str) -> list[str]:
        return [word, "fake"]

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
        return DictionaryForms(term, "")

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        return DictionarySeed(
            definitions=(),
            pronunciation="",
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
                part_of_speech_label=seed.part_of_speech_label,
                definitions=seed.definitions,
                example_text="",
                pronunciation=self.normalize_pronunciation(
                    seed.pronunciation or "",
                    primary or term,
                ),
                source_url="",
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        return f"source:{matched_term}" if has_entries else ""

    def usage_notes(
        self, bundles: list[DictionaryBundle], primary: str, term: str
    ) -> str:
        return ""

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        return ["fake-alt"]

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        return list(alternate_forms)

    def canonical_lookup_term(self, term: str) -> str:
        return f"canonical:{term}"

    def secondary_form(self, term: str) -> str:
        return f"secondary:{term}"

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        return pronunciation or f"pron:{primary}"

    def character_breakdown(self, primary: str, secondary: str) -> str:
        return f"breakdown:{primary}/{secondary}"

    def example_lookup_terms(
        self, primary: str, secondary: str, term: str
    ) -> list[str]:
        return [term, "fake"]

    def format_example_html(
        self, example_text: str, primary: str, secondary: str
    ) -> str:
        return f"formatted:{example_text}:{primary}:{secondary}"

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        return GeneratedWordAudioInput(
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> PreparedSentenceAudioInput:
        return PreparedSentenceAudioInput(
            sentence_text=f"plain:{example_html}",
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )


def _upsert_dependencies(
    client: FakeAddCardsClient,
    *,
    deck_name: str = "Chinese::Selected",
    model_name: str = "Selected Model",
    card_template: ChineseVocabTemplate | None = None,
    image_repository: FakeImageRepository | None = None,
    positioning_service: FakePositioningService | None = None,
) -> dict[str, object]:
    profile = StudyProfile(
        profile_id="profile-upsert",
        display_name="Profile Upsert",
        anki_runtime_id="primary",
        deck_name=deck_name,
        model_name=model_name,
    )
    template = card_template or ChineseVocabTemplate()
    repository = AnkiNoteRepository(
        profile=profile,
        client=client,
        required_fields=template.required_fields,
        note_key_field=template.note_key_field,
        audit_logger=FakeAuditLogger(),
        audit_context=AuditContext(operation_id="test-operation", profile_id=profile.profile_id, actor_user_id=123),
        operation_id="add-cards-test",
    )
    positioning = positioning_service or FakePositioningService()
    return {
        "repository_sessions": FakeRepositorySessions(repository),
        "card_template": template,
        "positioning_services": FakePositioningServiceFactory(positioning),
        "language_pack": FakeLanguagePack(),
        "audio_facade": FakeAudioFacade(),
        "image_repository": image_repository or FakeImageRepository(),
        "max_terms_per_command": 25,
        "example_provider": FakeExampleProvider(),
        "sense_fallback_provider": FakeSenseFallbackProvider(),
        "media_dir": TEST_MEDIA_DIR,
        "mutation_identity": MutationIdentity("add-cards-test"),
        "sync_coordinator": ImmediateMutationSyncCoordinator(),
    }


if __name__ == "__main__":
    unittest.main()
