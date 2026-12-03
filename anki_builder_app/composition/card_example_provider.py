"""Dishka providers for profile-scoped card workflow orchestration."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from dishka import Provider, Scope, provide

from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupProvider,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.content.examples import ExampleProvider as ContentExampleProvider
from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy
from anki_builder_app.content.examples.beginner import ChineseBeginnerExampleRanker
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.learning_corpora.index import LearningCorpusIndex, build_index
from anki_builder_app.content.learning_corpora.frequencies import CachedManualFrequencies, ManualFrequencyMemo
from anki_builder_app.content.learning_corpora.selection import LearningExampleSelection
from anki_builder_app.content.examples.beginner_tatoeba import (
    BeginnerExampleCandidateProvider,
)
from anki_builder_app.content.images import ImageMapRepository
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PostWriteSyncCoordinator,
)
from anki_builder_app.deck_content.positioning import (
    NewCardPositioningServiceFactory,
)
from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
)
from anki_builder_app.deck_content.templates import CardTemplate
from anki_builder_app.deck_content.workflows.manual_example_lookup import ManualExampleLookup
from anki_builder_app.deck_content.workflows.selective_add_examples import SelectiveSenseExampleWorkflow
from anki_builder_app.deck_content.workflows.reviewed_unsplit_add import (
    ReviewedUnsplitAddWorkflow,
)
from anki_builder_app.deck_content.workflows.unsplit_example_lookup import (
    UnsplitExampleLookup,
)
from anki_builder_app.languages import LanguagePack
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.observability.provider_events import ProviderEventSink


class CardExampleProvider(Provider):
    """Inject manual whole-card example selection independently of model review."""

    @provide(scope=Scope.APP)
    def learning_corpus_index(self, config: AppConfig) -> Iterator[LearningCorpusIndex]:
        bundle_dir = config.corpus.learning_corpus_bundle_dir
        if bundle_dir is None:
            index = LearningCorpusIndex(build_index((), purpose="bot", inputs={}), purpose="bot")
        else:
            index = LearningCorpusIndex.from_directory(bundle_dir)
        try:
            yield index
        finally:
            index.close()

    @provide(scope=Scope.REQUEST)
    def manual_frequency_memo(self, ranker: ChineseBeginnerExampleRanker) -> ManualFrequencyMemo:
        return ManualFrequencyMemo(ranker.frequencies)

    @provide(scope=Scope.REQUEST)
    def learning_example_selection(
        self, index: LearningCorpusIndex, tagger: TatoebaExampleSource,
        ranker: ChineseBeginnerExampleRanker,
        events: ProviderEventSink,
        frequencies: ManualFrequencyMemo,
    ) -> LearningExampleSelection:
        return LearningExampleSelection(index, tagger, replace(ranker, frequencies=frequencies),
                                        events, CachedManualFrequencies(frequencies))

    @provide(scope=Scope.REQUEST)
    def unsplit_example_lookup(
        self,
        profile: StudyProfile,
        beginner_ranker: ChineseBeginnerExampleRanker,
        beginner_forms: BeginnerFormPolicy,
        language_pack: LanguagePack,
        corpus_provider: CorpusExampleLookupProvider,
        corpus_source_registry: CorpusExampleSourceRegistry,
        tatoeba_provider: ContentExampleProvider,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
        beginner_tatoeba_provider: BeginnerExampleCandidateProvider,
        config: AppConfig,
    ) -> UnsplitExampleLookup:
        """Return whole-entry corpus and reviewed generation operations."""

        return UnsplitExampleLookup(
            language_pack=language_pack,
            corpus_provider=corpus_provider,
            corpus_source_registry=corpus_source_registry,
            tatoeba_provider=tatoeba_provider,
            sense_fallback_provider=sense_fallback_provider,
            beginner_tatoeba_provider=beginner_tatoeba_provider,
            example_lookup_timeout_seconds=config.corpus.edit_lookup_timeout_seconds,
            difficulty=profile.example_difficulty
            if profile.language_pack_id == "chinese"
            else "advanced",
            beginner_ranker=beginner_ranker,
            beginner_forms=beginner_forms,
        )

    @provide(scope=Scope.REQUEST)
    def manual_example_lookup(
        self,
        sense_lookup: SelectiveSenseExampleWorkflow,
        whole_lookup: UnsplitExampleLookup,
        language_pack: LanguagePack,
        corpus_provider: CorpusExampleLookupProvider,
        source_registry: CorpusExampleSourceRegistry,
        ranker: ChineseBeginnerExampleRanker,
        forms: BeginnerFormPolicy,
        config: AppConfig,
        learning: LearningExampleSelection,
        frequencies: ManualFrequencyMemo,
    ) -> ManualExampleLookup:
        manual_ranker = replace(ranker, frequencies=frequencies)
        return ManualExampleLookup(
            sense_lookup=replace(sense_lookup, beginner_ranker=manual_ranker),
            whole_lookup=replace(whole_lookup, beginner_ranker=manual_ranker),
            language_pack=language_pack, corpus_provider=corpus_provider,
            source_registry=source_registry, ranker=manual_ranker, forms=forms,
            timeout_seconds=config.corpus.add_card_lookup_timeout_seconds,
            learning=learning,
        )

    @provide(scope=Scope.REQUEST)
    def reviewed_unsplit_add(
        self,
        profile: StudyProfile,
        repository_sessions: AnkiNoteRepositorySessionFactory,
        card_template: CardTemplate,
        positioning_services: NewCardPositioningServiceFactory,
        language_pack: LanguagePack,
        audio_facade: AudioSynthesisFacade,
        image_repository: ImageMapRepository,
        sense_fallback_provider: SenseFallbackEnrichmentProvider,
        config: AppConfig,
        mutation_identity: MutationIdentity,
        sync_coordinator: PostWriteSyncCoordinator,
    ) -> ReviewedUnsplitAddWorkflow:
        """Return persistence for the reviewed unsplit add branch."""

        return ReviewedUnsplitAddWorkflow(
            profile=profile,
            repository_sessions=repository_sessions,
            card_template=card_template,
            positioning_services=positioning_services,
            language_pack=language_pack,
            audio_facade=audio_facade,
            image_repository=image_repository,
            media_dir=config.paths.profile_media_dir(
                profile.profile_id,
                profile.language_pack_id,
                profile.card_template_id,
            ),
            sense_fallback_provider=sense_fallback_provider,
            mutation_identity=mutation_identity,
            sync_coordinator=sync_coordinator,
        )
