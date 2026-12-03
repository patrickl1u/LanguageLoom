"""Dishka ownership for Auto-Split runtime dependencies."""

from __future__ import annotations

from collections.abc import Mapping

from dishka import Provider, Scope, provide

from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.content.auto_split.cache import AutoSplitCacheRegistry
from anki_builder_app.content.auto_split.config import SenseAutoSplitConfig
from anki_builder_app.content.auto_split.deterministic_policy import (
    FrozenAutoSplitDeterministicPolicy,
)
from anki_builder_app.content.auto_split.execution import (
    BoundedAutoSplitWorkCoordinator,
)
from anki_builder_app.content.auto_split.hanlp_analyzer import (
    VerifiedHanLPAutoSplitAnalyzer,
)
from anki_builder_app.content.auto_split.ollama_reviewer import (
    OllamaAutoSplitCandidateReviewer,
    UnavailableAutoSplitCandidateReviewer,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
    AutoSplitPolicyRelease,
)
from anki_builder_app.content.auto_split.ports import (
    AutoSplitCandidateReviewer,
    AutoSplitCorpusLookup,
    AutoSplitCorpusReleaseIdentity,
    AutoSplitDeterministicPolicy,
    AutoSplitLinguisticAnalyzer,
    AutoSplitPolicyEvidenceSink,
    AutoSplitQualificationTraceSink,
    AutoSplitWorkCoordinator,
    NoOpAutoSplitQualificationTraceSink,
    SenseAutoSplitProvider,
)
from anki_builder_app.content.auto_split.service import AutoSplitService
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.deck_content.workflows.auto_split_review import (
    AutoSplitExposurePolicy,
)

from .context import DiscordRequestContext


_CONTEXT_FIELDS = frozenset(
    {"profile_id", "language_pack_id", "card_template_id", "user_id"}
)
_PROPOSAL_DETAIL_FIELDS = frozenset(
    {
        "entrypoint",
        "status",
        "reason",
        "suggestion_count",
        "abstention_count",
        "elapsed_ms",
        "cache_hit",
        "policy_version",
        "model_digest",
        "corpus_release_id",
    }
)
_CONFIRMED_DETAIL_FIELDS = frozenset(
    {
        "entrypoint",
        "active_sense_count",
        "suspended_sense_count",
        "omitted_sense_count",
        "policy_version",
        "model_digest",
        "corpus_release_id",
    }
)
_CANDIDATE_COVERAGE_DETAIL_FIELDS = frozenset(
    {
        "entrypoint",
        "review_case_count",
        "assigned_sense_count",
        "fallback_suggestion_count",
        "exhausted_sense_count",
        "policy_version",
    }
)


class ProviderEventAutoSplitEvidenceSink:
    """Map privacy-safe Auto-Split fields into the shared event sink."""

    def __init__(self, sink: ProviderEventSink) -> None:
        self.sink = sink

    def record(
        self,
        event: str,
        fields: tuple[tuple[str, str | int | float | bool], ...],
    ) -> None:
        values = dict(fields)
        detail_fields = (
            _PROPOSAL_DETAIL_FIELDS
            if event == "auto_split_proposal"
            else _CONFIRMED_DETAIL_FIELDS
            if event == "auto_split_confirmed"
            else _CANDIDATE_COVERAGE_DETAIL_FIELDS
            if event == "auto_split_candidate_coverage"
            else frozenset()
        )
        if not detail_fields or set(values) != _CONTEXT_FIELDS | detail_fields:
            raise ValueError("Auto-Split evidence fields violate the privacy contract")
        details: Mapping[str, object] = {
            key: values[key] for key in sorted(detail_fields)
        }
        raw_user_id = values["user_id"]
        self.sink.record(
            event,
            context=ProviderEventContext(
                profile_id=str(values["profile_id"]),
                language_pack_id=str(values["language_pack_id"]),
                card_template_id=str(values["card_template_id"]),
                provider_id="auto_split",
                user_id=(int(raw_user_id) if raw_user_id else None),
            ),
            details=details,
        )


class AutoSplitProvider(Provider):
    """Provide app-owned adapters and a request-owned recommendation service."""

    @provide(scope=Scope.APP)
    def sense_auto_split_config(self, config: AppConfig) -> SenseAutoSplitConfig:
        return config.sense_auto_split

    @provide(scope=Scope.APP)
    def auto_split_policy_release(self) -> AutoSplitPolicyRelease:
        return INITIAL_AUTO_SPLIT_POLICY_RELEASE

    @provide(scope=Scope.APP)
    def auto_split_exposure_policy(
        self,
        config: SenseAutoSplitConfig,
        release: AutoSplitPolicyRelease,
    ) -> AutoSplitExposurePolicy:
        return AutoSplitExposurePolicy(config, release)

    @provide(scope=Scope.APP)
    def auto_split_cache_registry(self) -> AutoSplitCacheRegistry:
        return AutoSplitCacheRegistry()

    @provide(scope=Scope.APP)
    def auto_split_work_coordinator(
        self,
        config: SenseAutoSplitConfig,
    ) -> AutoSplitWorkCoordinator:
        return BoundedAutoSplitWorkCoordinator(max_pending=config.max_pending)

    @provide(scope=Scope.APP)
    def auto_split_deterministic_policy(self) -> AutoSplitDeterministicPolicy:
        return FrozenAutoSplitDeterministicPolicy()

    @provide(scope=Scope.APP)
    def auto_split_evidence_sink(
        self,
        provider_sink: ProviderEventSink,
    ) -> AutoSplitPolicyEvidenceSink:
        return ProviderEventAutoSplitEvidenceSink(provider_sink)

    @provide(scope=Scope.APP)
    def auto_split_qualification_trace_sink(
        self,
    ) -> AutoSplitQualificationTraceSink:
        return NoOpAutoSplitQualificationTraceSink()

    @provide(scope=Scope.APP)
    def auto_split_analyzer(
        self,
        config: SenseAutoSplitConfig,
        release: AutoSplitPolicyRelease,
    ) -> AutoSplitLinguisticAnalyzer:
        return VerifiedHanLPAutoSplitAnalyzer(config.hanlp_model_path, release)

    @provide(scope=Scope.APP)
    def auto_split_reviewer(
        self,
        config: SenseAutoSplitConfig,
        release: AutoSplitPolicyRelease,
        http_client: ExternalHttpClient,
        qualification_trace_sink: AutoSplitQualificationTraceSink,
    ) -> AutoSplitCandidateReviewer:
        if not config.ollama_base_url:
            return UnavailableAutoSplitCandidateReviewer()
        return OllamaAutoSplitCandidateReviewer(
            ExternalHttpOllamaClient(config.ollama_base_url, http_client),
            release,
            qualification_trace_sink,
        )

    @provide(scope=Scope.APP)
    def auto_split_corpus_lookup(
        self,
        client: CorpusServiceClient,
    ) -> AutoSplitCorpusLookup:
        return client

    @provide(scope=Scope.APP)
    def auto_split_corpus_release_identity(
        self,
        client: CorpusServiceClient,
    ) -> AutoSplitCorpusReleaseIdentity:
        return client

    @provide(scope=Scope.REQUEST)
    def sense_auto_split_provider(
        self,
        app_config: AppConfig,
        config: SenseAutoSplitConfig,
        release: AutoSplitPolicyRelease,
        profile: StudyProfile,
        context: DiscordRequestContext,
        corpus_lookup: AutoSplitCorpusLookup,
        corpus_release_identity: AutoSplitCorpusReleaseIdentity,
        analyzer: AutoSplitLinguisticAnalyzer,
        deterministic_policy: AutoSplitDeterministicPolicy,
        reviewer: AutoSplitCandidateReviewer,
        cache_registry: AutoSplitCacheRegistry,
        coordinator: AutoSplitWorkCoordinator,
        evidence_sink: AutoSplitPolicyEvidenceSink,
        qualification_trace_sink: AutoSplitQualificationTraceSink,
        readability_ranker: ChineseReadabilityRanker,
    ) -> SenseAutoSplitProvider:
        cache_path = app_config.paths.profile_sense_auto_split_cache_path(
            profile.profile_id,
            profile.language_pack_id,
            profile.card_template_id,
        )
        return AutoSplitService(
            config=config,
            release=release,
            profile_id=profile.profile_id,
            user_id=context.user_id,
            entrypoint=context.operation_name,
            corpus_lookup=corpus_lookup,
            corpus_release_identity=corpus_release_identity,
            analyzer=analyzer,
            deterministic_policy=deterministic_policy,
            reviewer=reviewer,
            cache=cache_registry.for_path(
                cache_path,
                max_entries=config.cache_max_entries,
            ),
            coordinator=coordinator,
            evidence_sink=evidence_sink,
            qualification_trace_sink=qualification_trace_sink,
            example_difficulty=profile.example_difficulty if profile.language_pack_id == "chinese" else "advanced",
            readability_ranker=readability_ranker,
        )
