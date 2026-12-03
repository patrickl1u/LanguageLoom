"""Dishka provider for the practice subsystem."""

from __future__ import annotations

from dishka import Provider, Scope, provide

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.audio.facade import AudioSynthesisFacade
from anki_builder_app.audio.service import AudioService
from anki_builder_app.audio.voices import ChineseVoiceSelection
from anki_builder_app.configuration.runtime import AppConfig
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.practice.application.idle_prefetch import (
    IdlePrefetchSettings,
    PracticeIdlePrefetchLoop,
)
from anki_builder_app.practice.application.ports import (
    PracticeLLMProvider,
    ReadingContextProvider,
)
from anki_builder_app.practice.application.prefetch import PracticePassagePrefetcher
from anki_builder_app.practice.application.reading import (
    LLMReadingDrillProvider,
    ReadingDrillProvider,
)
from anki_builder_app.practice.application.service import PracticeService
from anki_builder_app.practice.application.writing import (
    LLMSentenceWritingProvider,
    WritingDrillProvider,
)
from anki_builder_app.practice.bootstrap.config import PracticeConfig
from anki_builder_app.practice.infrastructure.anki.unit_of_work import (
    GatewayPracticeAnkiUnitOfWork,
)
from anki_builder_app.practice.infrastructure.audio.service import PracticeAudioService
from anki_builder_app.practice.infrastructure.audio.tts import PracticeTTSService
from anki_builder_app.practice.infrastructure.corpus.reading_context import NullReadingContextProvider
from anki_builder_app.practice.infrastructure.llm.disabled import DisabledProvider
from anki_builder_app.practice.infrastructure.llm.llama_cpp import LlamaCppProvider
from anki_builder_app.practice.infrastructure.llm.ollama import OllamaProvider
from anki_builder_app.practice.infrastructure.persistence.activity_log import PracticeActivityLog
from anki_builder_app.practice.infrastructure.persistence.passage_cache import PracticePassageCache
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)

from .context import DiscordRequestContext


class PracticeProvider(Provider):
    """Provide the complete application-scoped practice dependency graph."""

    @provide(scope=Scope.APP)
    def practice_config(self, config: AppConfig) -> PracticeConfig:
        """Return the typed practice runtime configuration."""

        return config.practice

    @provide(scope=Scope.APP)
    def practice_llm_provider(
        self,
        practice_config: PracticeConfig,
    ) -> PracticeLLMProvider:
        """Return the configured practice LLM provider."""

        provider = practice_config.llm.provider
        if provider == "ollama":
            return OllamaProvider(
                base_url=practice_config.llm.ollama_base_url,
                model=practice_config.llm.ollama_model,
                timeout_seconds=practice_config.llm.timeout_seconds,
            )
        if provider == "llama_cpp":
            return LlamaCppProvider(
                base_url=practice_config.llm.llama_cpp_base_url,
                model=practice_config.llm.llama_cpp_model,
                api_key=practice_config.llm.llama_cpp_api_key,
                timeout_seconds=practice_config.llm.timeout_seconds,
            )
        return DisabledProvider()

    @provide(scope=Scope.APP)
    def practice_activity_log(self, practice_config: PracticeConfig) -> PracticeActivityLog:
        """Return the practice activity log bound to the configured runtime DB."""

        return PracticeActivityLog(
            practice_config.paths.database_path,
            default_timezone_name=practice_config.access.default_timezone,
        )

    @provide(scope=Scope.REQUEST)
    def practice_anki_unit_of_work(
        self,
        profile: StudyProfile,
        context: DiscordRequestContext,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        gateway: AnkiGatewayClientFactory,
        canonical_unit_of_work: CanonicalUnitOfWorkFactory,
        access_policy: AnkiAccessPolicy,
        practice_config: PracticeConfig,
    ) -> GatewayPracticeAnkiUnitOfWork:
        """Return user-owned practice operations routed through the gateway."""

        access_policy.ensure_can_access(context=context, profile=profile)
        if context.user_id is None or profile.owner_user_id is None:
            raise PermissionError("Practice requires an owned study profile.")
        app_user = identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(context.user_id),
        )
        if app_user is None:
            raise PermissionError("Practice requires a registered application user.")
        account = accounts.account_for_user(app_user.id)
        if account is None:
            raise PermissionError("Practice requires an owned Anki account.")
        if account.registration_status != "registered":
            raise PermissionError(
                "Practice requires completed Anki account registration."
            )
        return GatewayPracticeAnkiUnitOfWork(
            gateway=gateway,
            canonical_unit_of_work=canonical_unit_of_work,
            runtime_id=profile.anki_runtime_id,
            profile_name=account.anki_profile_name,
            account_id=account.account_id,
            app_user_id=app_user.id,
            actor_user_id=context.user_id,
            profile_id=profile.profile_id,
            priority=context.operation_priority,
            profile_sync_state=account.required_sync_state(),
            model_name=profile.model_name,
            deck_name=practice_config.progress_deck_name,
            sync_before_progress=practice_config.sync.sync_before_progress,
            allow_stale_progress=practice_config.sync.allow_stale_progress,
        )

    @provide(scope=Scope.APP)
    def practice_passage_cache(self, practice_config: PracticeConfig) -> PracticePassageCache:
        """Return the shared practice passage cache."""

        return PracticePassageCache(practice_config.paths.database_path)

    @provide(scope=Scope.APP)
    def practice_reading_context_provider(
        self,
        practice_config: PracticeConfig,
        corpus_client: CorpusServiceClient,
    ) -> ReadingContextProvider:
        """Return the configured practice reading-context provider."""

        if not practice_config.reading_context.enabled:
            return NullReadingContextProvider()
        return corpus_client

    @provide(scope=Scope.APP)
    def practice_reading_provider(
        self,
        llm_provider: PracticeLLMProvider,
        context_provider: ReadingContextProvider,
        passage_cache: PracticePassageCache,
        practice_config: PracticeConfig,
    ) -> ReadingDrillProvider:
        """Return the practice reading drill provider."""

        return LLMReadingDrillProvider(
            llm_provider,
            context_provider,
            passage_cache,
            persona_prompt=practice_config.llm.persona_prompt,
            consume_prepared_passages=practice_config.reading_context.consume_prepared_passages,
        )

    @provide(scope=Scope.APP)
    def practice_writing_provider(
        self,
        llm_provider: PracticeLLMProvider,
        practice_config: PracticeConfig,
    ) -> WritingDrillProvider:
        """Return the practice writing drill provider."""

        return LLMSentenceWritingProvider(
            llm_provider,
            target_register=practice_config.writing.target_register,
            register_grading_enabled=practice_config.writing.register_grading_enabled,
            persona_prompt=practice_config.llm.persona_prompt,
        )

    @provide(scope=Scope.REQUEST)
    def practice_service(
        self,
        anki: GatewayPracticeAnkiUnitOfWork,
        llm_provider: PracticeLLMProvider,
        reading_provider: ReadingDrillProvider,
        writing_provider: WritingDrillProvider,
        activity_log: PracticeActivityLog,
        practice_config: PracticeConfig,
    ) -> PracticeService:
        """Return the main practice application service."""

        return PracticeService(
            anki=anki,
            llm_provider=llm_provider,
            reading_provider=reading_provider,
            writing_provider=writing_provider,
            activity_log=activity_log,
            persona_prompt=practice_config.llm.persona_prompt,
        )

    @provide(scope=Scope.REQUEST)
    def practice_tts_service(
        self,
        practice_config: PracticeConfig,
        audio_service: AudioService,
        voice: ChineseVoiceSelection,
    ) -> PracticeTTSService:
        """Return practice TTS bound to the configured audio directory."""

        return PracticeTTSService(
            output_dir=practice_config.paths.audio_dir,
            audio_facade=AudioSynthesisFacade(
                service=audio_service, language_id="zh", preset=voice.preset,
            ),
        )

    @provide(scope=Scope.REQUEST)
    def practice_audio_service(self, tts_service: PracticeTTSService) -> PracticeAudioService:
        """Return practice audio synthesis helpers."""

        return PracticeAudioService(tts_service=tts_service)

    @provide(scope=Scope.REQUEST)
    def practice_passage_prefetcher(
        self,
        practice_service: PracticeService,
        passage_cache: PracticePassageCache,
        context_provider: ReadingContextProvider,
        practice_config: PracticeConfig,
    ) -> PracticePassagePrefetcher:
        """Return practice passage prefetch workflow."""

        return PracticePassagePrefetcher(
            service=practice_service,
            cache=passage_cache,
            context_provider=context_provider,
            persona_prompt=practice_config.llm.persona_prompt,
        )

    @provide(scope=Scope.APP)
    def practice_idle_prefetch_settings(self, practice_config: PracticeConfig) -> IdlePrefetchSettings:
        """Return practice idle-prefetch loop settings."""

        idle = practice_config.idle_prefetch
        return IdlePrefetchSettings(
            enabled=practice_config.access.enabled and idle.enabled,
            user_id=idle.user_id,
            interval_seconds=idle.interval_seconds,
            initial_delay_seconds=idle.initial_delay_seconds,
            ready_threshold=idle.ready_threshold,
            card_limit=idle.card_limit,
            passages_per_card=idle.passages_per_card,
            generate_questions=idle.generate_questions,
        )

    @provide(scope=Scope.REQUEST)
    def practice_idle_prefetch_loop(
        self,
        settings: IdlePrefetchSettings,
        passage_cache: PracticePassageCache,
        prefetcher: PracticePassagePrefetcher,
    ) -> PracticeIdlePrefetchLoop:
        """Return practice idle-prefetch background loop."""

        return PracticeIdlePrefetchLoop(
            settings=settings,
            cache=passage_cache,
            prefetcher=prefetcher,
        )
