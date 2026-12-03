"""Dishka providers for core application services."""

from __future__ import annotations

from collections.abc import Iterator
from dishka import Provider, Scope, from_context, provide

from anki_builder_app.concurrency.config import BlockingWorkConfig
from anki_builder_app.concurrency.execution import MutationExecutor, ProviderExecutor
from anki_builder_app.concurrency.lookup import LookupExecutor
from anki_builder_app.configuration.runtime import (
    AppConfig,
    BotConfig,
)
from anki_builder_app.interfaces.discord.edit_sessions.image_uploads import ImageUploadSessions
from anki_builder_app.observability.audit import AuditEventSink
from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.observability.provider_events import ProviderEventSink
from anki_builder_app.observability.provider_stdout import (
    JsonStdoutProviderEventSink,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.user_onboarding.config import OnboardingConfig

from .context import DiscordRequestContext


class AppProvider(Provider):
    """Provide configuration and process-wide core services."""

    config = from_context(provides=AppConfig, scope=Scope.APP)
    discord_context = from_context(
        provides=DiscordRequestContext,
        scope=Scope.REQUEST,
    )

    @provide(scope=Scope.APP)
    def image_upload_sessions(self) -> ImageUploadSessions:
        """Share Discord upload admission across panels in this process."""
        return ImageUploadSessions()

    @provide(scope=Scope.APP)
    def bot_config(self, config: AppConfig) -> BotConfig:
        """Return Discord/Anki settings from the central app config."""

        return config.bot

    @provide(scope=Scope.APP)
    def blocking_work_config(self, config: AppConfig) -> BlockingWorkConfig:
        """Return bounded blocking-provider capacity for process bootstraps."""

        return config.blocking_work

    @provide(scope=Scope.APP)
    def lookup_executor(self, config: AppConfig) -> Iterator[LookupExecutor]:
        """Own the independent dictionary pool; async adapters drain before close."""
        executor = LookupExecutor(config.lookup_work)
        try:
            yield executor
        finally:
            executor.close()

    @provide(scope=Scope.APP)
    def provider_executor(self, config: AppConfig) -> Iterator[ProviderExecutor]:
        """Own provider workers independently from lookup and Anki mutations."""

        executor = ProviderExecutor(config.provider_work)
        try:
            yield executor
        finally:
            executor.close()

    @provide(scope=Scope.APP)
    def mutation_executor(self, config: AppConfig) -> Iterator[MutationExecutor]:
        """Own fair, user-bounded Anki mutation workers."""

        executor = MutationExecutor(config.mutation_work)
        try:
            yield executor
        finally:
            executor.close()

    @provide(scope=Scope.APP)
    def onboarding_config(self, config: AppConfig) -> OnboardingConfig:
        return config.onboarding

    @provide(scope=Scope.APP)
    def audit_event_sink(self, database: RuntimeDatabase) -> AuditEventSink:
        """Return the structured audit sink for workflow writes."""

        return SqliteAuditEventStore(database)

    @provide(scope=Scope.APP)
    def provider_event_sink(self) -> ProviderEventSink:
        """Return the structured provider diagnostics sink."""

        return JsonStdoutProviderEventSink()
