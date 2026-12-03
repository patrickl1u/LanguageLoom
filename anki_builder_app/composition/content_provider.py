"""Dishka providers for dictionary, corpus, example, and enrichment content."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide
import requests

from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.content.corpora.example_retrieval import (
    CompositeCorpusExampleLookupProvider,
    CorpusExampleLookupProvider,
    CorpusExampleSourceRegistry,
)
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.content.corpora.opus_cwb_examples import (
    DefaultOpusCwbExampleProvider,
    OpusCwbConfig,
)
from anki_builder_app.content.definition_lookup import (
    DefinitionEvidenceProvider,
    DefinitionLookupProvider,
    ZhwikiDefinitionLookupConfig,
    ZhwikiDefinitionLookupProvider,
)
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.sound_search import (
    MandarinSoundIndex,
    MandarinSoundSearch,
)
from anki_builder_app.content.dictionaries.kaikki import KaikkiSettings
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack
from anki_builder_app.content.dictionaries.unihan import UnihanSettings, UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import (
    WiktionarySettings,
    WiktionaryUsageNoteSource,
)
from anki_builder_app.content.examples import (
    ExampleProvider as ContentExampleProvider,
    TatoebaExampleProvider,
)
from anki_builder_app.content.examples.factory import create_configured_tatoeba_source
from anki_builder_app.content.examples.beginner_tatoeba import (
    BeginnerExampleCandidateProvider, BeginnerTatoebaCandidateProvider,
)
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.content.examples.beginner import (
    BeginnerExamplePolicy, ChineseBeginnerExampleRanker, INITIAL_BEGINNER_POLICY,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.images import ImageMapRepository, JsonImageMapRepository
from anki_builder_app.content.llm.sense_fallback.cache import (
    SenseFallbackCacheRegistry,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    SenseFallbackConfig,
)
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.content.llm.sense_fallback.service import (
    create_ollama_sense_fallback_service,
)
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.deck_content.workflows.add_card_examples import (
    AddCardExampleProvider,
    AddCardExampleSourceRegistry,
    IndexedCorpusAddCardExampleProvider,
    LanguagePackAddCardExampleProvider,
    TatoebaAddCardExampleProvider,
)
from anki_builder_app.deck_content.workflows.edit_examples import (
    DefaultEditExampleProvider,
    EditExampleProvider,
)
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
)
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.external.requests_http import WorkerRequestsHttpClient
from anki_builder_app.languages import LanguagePack
from anki_builder_app.study_profiles.models import StudyProfile

from anki_builder_app.content.examples.beginner_forms import BeginnerFormPolicy

from .context import DiscordRequestContext


def _provider_log_context(
    profile: StudyProfile,
    context: DiscordRequestContext,
    provider_id: str,
) -> ProviderEventContext:
    return ProviderEventContext(
        profile_id=profile.profile_id,
        language_pack_id=profile.language_pack_id,
        card_template_id=profile.card_template_id,
        provider_id=provider_id,
        user_id=context.user_id,
        guild_id=context.guild_id,
        channel_id=context.channel_id,
    )


def _provider_cache_scope(profile: StudyProfile) -> str:
    return "||".join(
        (
            f"profile:{profile.profile_id}",
            f"language:{profile.language_pack_id}",
            f"template:{profile.card_template_id}",
        )
    )


class ContentProvider(Provider):
    """Provide application and request-scoped content dependencies."""

    @provide(scope=Scope.APP)
    def external_http_client(self) -> Iterator[ExternalHttpClient]:
        """Own worker-local requests sessions for concurrent provider adapters."""

        client = WorkerRequestsHttpClient(requests.Session)
        try:
            yield client
        finally:
            client.close()

    @provide(scope=Scope.APP)
    def corpus_service_client(
        self,
        config: AppConfig,
        http_client: ExternalHttpClient,
    ) -> CorpusServiceClient:
        """Return the shared read-only corpus service client."""

        service = config.corpus_service
        return CorpusServiceClient(
            base_url=service.base_url,
            auth_token=service.auth_token,
            timeout_seconds=service.request_timeout_seconds,
            http_client=http_client,
        )

    @provide(scope=Scope.REQUEST)
    def chinese_readability_ranker(
        self, corpus_client: CorpusServiceClient,
    ) -> ChineseReadabilityRanker:
        return ChineseReadabilityRanker(corpus_client)

    @provide(scope=Scope.APP)
    def beginner_form_policy(self, cedict: CedictSource) -> BeginnerFormPolicy:
        return BeginnerFormPolicy(cedict)

    @provide(scope=Scope.APP)
    def beginner_example_policy(self) -> BeginnerExamplePolicy:
        return INITIAL_BEGINNER_POLICY

    @provide(scope=Scope.REQUEST)
    def chinese_beginner_ranker(
        self, corpus_client: CorpusServiceClient, language_pack: LanguagePack,
        policy: BeginnerExamplePolicy,
    ) -> ChineseBeginnerExampleRanker:
        return ChineseBeginnerExampleRanker(corpus_client, language_pack.secondary_form, policy)

    @provide(scope=Scope.APP)
    def kaikki_settings(self, config: AppConfig) -> KaikkiSettings:
        """Return configured external dictionary transport settings."""

        return KaikkiSettings(
            verify_ssl=config.dictionary.kaikki_verify_ssl,
            timeout_seconds=config.dictionary.kaikki_timeout_seconds,
        )

    @provide(scope=Scope.APP)
    def cedict_source(self, config: AppConfig) -> CedictSource:
        """Return the configured instance-owned CC-CEDICT source."""

        return CedictSource(config.dictionary.cedict_path)

    @provide(scope=Scope.APP)
    def mandarin_sound_index(self, source: CedictSource) -> MandarinSoundIndex:
        return MandarinSoundIndex(source)

    @provide(scope=Scope.APP)
    def mandarin_sound_search(
        self,
        index: MandarinSoundIndex,
        corpus: CorpusServiceClient,
        chinese: ChineseLanguagePack,
    ) -> MandarinSoundSearch:
        # The app-scoped language pack already owns the configured Kaikki source.
        # Reuse its cache rather than constructing another dictionary client.
        return MandarinSoundSearch(index, corpus, chinese.kaikki_source)

    @provide(scope=Scope.APP)
    def unihan_source(
        self,
        config: AppConfig,
        http_client: ExternalHttpClient,
    ) -> UnihanSource:
        """Return the configured instance-owned Unihan source."""

        return UnihanSource(
            UnihanSettings(
                zip_path=config.dictionary.unihan_zip_path,
                download_timeout_seconds=config.dictionary.unihan_download_timeout_seconds,
            ),
            http_client,
        )

    @provide(scope=Scope.APP)
    def wiktionary_usage_note_source(
        self,
        config: AppConfig,
        http_client: ExternalHttpClient,
    ) -> WiktionaryUsageNoteSource:
        """Return the configured instance-owned Wiktionary usage-note source."""

        return WiktionaryUsageNoteSource(
            WiktionarySettings(
                cache_path=config.dictionary.wiktionary_cache_path,
                timeout_seconds=config.dictionary.wiktionary_timeout_seconds,
                user_agent=config.dictionary.wiktionary_user_agent,
            ),
            http_client,
        )

    @provide(scope=Scope.REQUEST)
    def definition_evidence_provider(
        self,
        client: CorpusServiceClient,
    ) -> DefinitionEvidenceProvider:
        """Expose shared zhwiki evidence through its domain port."""

        return client

    @provide(scope=Scope.REQUEST)
    def opus_cwb_example_provider(
        self,
        config: AppConfig,
        profile: StudyProfile,
        context: DiscordRequestContext,
        provider_logger: ProviderEventSink,
        http_client: ExternalHttpClient,
    ) -> DefaultOpusCwbExampleProvider:
        """Return the configured OPUS CWB provider."""

        return DefaultOpusCwbExampleProvider(
            OpusCwbConfig(
                enabled=config.corpus.opus_cwb_enabled,
                corpora=config.corpus.opus_cwb_corpora,
                cache_dir=config.corpus.opus_cwb_cache_dir,
                base_url=config.corpus.opus_cwb_base_url,
                showmax=config.corpus.opus_cwb_showmax,
                timeout=config.corpus.opus_cwb_timeout_seconds,
                delay=config.corpus.opus_cwb_delay_seconds,
                user_agent=config.corpus.opus_cwb_user_agent,
            ),
            http_client,
            logger=provider_logger,
            log_context=_provider_log_context(profile, context, "opus_cwb"),
        )

    @provide(scope=Scope.REQUEST)
    def corpus_example_lookup_provider(
        self,
        corpus_client: CorpusServiceClient,
        opus_provider: DefaultOpusCwbExampleProvider,
    ) -> CorpusExampleLookupProvider:
        """Return the configured composite corpus example lookup provider."""

        return CompositeCorpusExampleLookupProvider((corpus_client, opus_provider))

    @provide(scope=Scope.REQUEST)
    def corpus_example_source_registry(
        self,
        corpus_provider: CorpusExampleLookupProvider,
    ) -> CorpusExampleSourceRegistry:
        """Return source policy registry for configured corpus providers."""

        return CorpusExampleSourceRegistry(corpus_provider.source_policies())

    @provide(scope=Scope.REQUEST)
    def tatoeba_example_provider(
        self,
        profile: StudyProfile,
        context: DiscordRequestContext,
        provider_logger: ProviderEventSink,
        tatoeba_source: TatoebaExampleSource,
        language_pack: LanguagePack,
    ) -> ContentExampleProvider:
        """Return the configured Tatoeba example source."""

        return TatoebaExampleProvider(
            source_adapter=tatoeba_source,
            cache_scope=_provider_cache_scope(profile),
            language_code=language_pack.tatoeba_language_code(),
            logger=provider_logger,
            log_context=_provider_log_context(profile, context, "tatoeba"),
        )

    @provide(scope=Scope.REQUEST)
    def beginner_tatoeba_candidate_provider(
        self, profile: StudyProfile, context: DiscordRequestContext,
        provider_logger: ProviderEventSink, tatoeba_source: TatoebaExampleSource,
    ) -> BeginnerExampleCandidateProvider:
        return BeginnerTatoebaCandidateProvider(
            source_adapter=tatoeba_source,
            cache_scope=_provider_cache_scope(profile),
            logger=provider_logger,
            log_context=_provider_log_context(profile, context, "tatoeba"),
        )

    @provide(scope=Scope.APP)
    def tatoeba_source(
        self,
        config: AppConfig,
        http_client: ExternalHttpClient,
    ) -> TatoebaExampleSource:
        """Return the configured shared Tatoeba/HanLP source."""

        return create_configured_tatoeba_source(config.tatoeba, http_client)

    @provide(scope=Scope.APP)
    def sense_fallback_cache_registry(self) -> SenseFallbackCacheRegistry:
        """Return application-owned profile cache repositories."""

        return SenseFallbackCacheRegistry()

    @provide(scope=Scope.REQUEST)
    def add_card_example_source_registry(
        self,
        config: AppConfig,
        corpus_provider: CorpusExampleLookupProvider,
        corpus_source_registry: CorpusExampleSourceRegistry,
        tatoeba_provider: ContentExampleProvider,
        profile: StudyProfile,
        readability_ranker: ChineseReadabilityRanker,
    ) -> AddCardExampleSourceRegistry:
        """Return ordered add-card example sources."""

        return AddCardExampleSourceRegistry(
            (
                LanguagePackAddCardExampleProvider(),
                IndexedCorpusAddCardExampleProvider(
                    corpus_provider,
                    corpus_source_registry,
                    timeout_seconds=config.corpus.add_card_lookup_timeout_seconds,
                    difficulty=profile.example_difficulty if profile.language_pack_id == "chinese" else "advanced",
                    readability_ranker=readability_ranker,
                ),
                TatoebaAddCardExampleProvider(tatoeba_provider),
            ),
            difficulty=profile.example_difficulty if profile.language_pack_id == "chinese" else "advanced",
        )

    @provide(scope=Scope.REQUEST)
    def add_card_example_provider(
        self,
        source_registry: AddCardExampleSourceRegistry,
    ) -> AddCardExampleProvider:
        """Return the current add-card example lookup provider."""

        return source_registry

    @provide(scope=Scope.REQUEST)
    def edit_example_provider(
        self,
        profile: StudyProfile,
        readability_ranker: ChineseReadabilityRanker,
        config: AppConfig,
        corpus_provider: CorpusExampleLookupProvider,
        corpus_source_registry: CorpusExampleSourceRegistry,
        tatoeba_provider: ContentExampleProvider,
    ) -> EditExampleProvider:
        """Return the current edit-card example lookup provider."""

        return DefaultEditExampleProvider(
            corpus_provider,
            corpus_source_registry,
            tatoeba_provider,
            corpus_timeout_seconds=config.corpus.edit_lookup_timeout_seconds,
            difficulty=profile.example_difficulty if profile.language_pack_id == "chinese" else "advanced",
            readability_ranker=readability_ranker,
        )

    @provide(scope=Scope.REQUEST)
    def sense_fallback_enrichment_provider(
        self,
        profile: StudyProfile,
        provider_logger: ProviderEventSink,
        config: AppConfig,
        cache_registry: SenseFallbackCacheRegistry,
        http_client: ExternalHttpClient,
    ) -> SenseFallbackEnrichmentProvider:
        """Return the profile-scoped local fallback provider for split senses."""

        fallback_config = config.sense_fallback
        cache_path = config.paths.profile_sense_fallback_cache_path(
            profile.profile_id,
            profile.language_pack_id,
            profile.card_template_id,
        )
        return create_ollama_sense_fallback_service(
            SenseFallbackConfig(
                enabled=fallback_config.enabled,
                model=fallback_config.model,
                timeout_seconds=fallback_config.timeout_seconds,
                cache_path=cache_path,
                cache_version="v1",
                profile_id=profile.profile_id,
                language_pack_id=profile.language_pack_id,
                card_template_id=profile.card_template_id,
                provider_id="ollama",
                temperature=fallback_config.temperature,
                top_p=fallback_config.top_p,
                top_k=fallback_config.top_k,
                seed=fallback_config.seed,
                num_ctx=fallback_config.num_ctx,
                num_predict=fallback_config.num_predict,
                thinking=fallback_config.thinking,
                definition_model=fallback_config.definition_model,
                example_generation_model=fallback_config.example_generation_model,
                example_judge_model=fallback_config.example_judge_model,
                definition_thinking=fallback_config.definition_thinking,
                example_generation_thinking=fallback_config.example_generation_thinking,
                example_judge_thinking=fallback_config.example_judge_thinking,
            ),
            provider_logger,
            cache_registry=cache_registry,
            client=ExternalHttpOllamaClient(fallback_config.base_url, http_client),
        )

    @provide(scope=Scope.REQUEST)
    def definition_lookup_provider(
        self,
        config: AppConfig,
        evidence_provider: DefinitionEvidenceProvider,
        provider_logger: ProviderEventSink,
        profile: StudyProfile,
        context: DiscordRequestContext,
        http_client: ExternalHttpClient,
    ) -> DefinitionLookupProvider:
        """Return explicit rare-word definition lookup backed by zhwiki evidence."""

        lookup = config.definition_lookup
        return ZhwikiDefinitionLookupProvider(
            ZhwikiDefinitionLookupConfig(
                enabled=lookup.enabled,
                model=lookup.model,
                timeout_seconds=lookup.timeout_seconds,
                max_examples=lookup.max_examples,
                candidate_limit=lookup.candidate_limit,
                temperature=lookup.temperature,
                top_p=lookup.top_p,
                top_k=lookup.top_k,
                seed=lookup.seed,
                num_predict=lookup.num_predict,
                thinking=lookup.thinking,
            ),
            evidence_provider,
            ExternalHttpOllamaClient(lookup.base_url, http_client),
            provider_logger,
            _provider_log_context(profile, context, "ollama"),
        )

    @provide(scope=Scope.APP)
    def image_map_repository(self, config: BotConfig) -> ImageMapRepository:
        """Return the configured image map lookup repository."""

        return JsonImageMapRepository(config.image_map_path)
