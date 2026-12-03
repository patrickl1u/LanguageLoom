"""Typed Dishka-backed dependencies for HTTP and WebSocket requests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, cast

from starlette.requests import HTTPConnection

from anki_builder_app.administration.identity import (
    DiscordIdentityMigrationService,
)
from anki_builder_app.administration.acting import (
    ActingUserAdministrationService,
)
from anki_builder_app.administration.onboarding import OnboardingDecisionService
from anki_builder_app.administration.settings import UserSettingsTransferService
from anki_builder_app.administration.sync import SyncAdministrationService
from anki_builder_app.administration.targets import TargetAdministrationService
from anki_builder_app.administration.users import UserAdministrationService
from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)
from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.audio_refresh.ports import AudioRefreshReader
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.publication import (
    RegistrationPublicationService,
)
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)
from anki_builder_app.user_onboarding.ports import OnboardingRequestReader
from anki_builder_app.user_onboarding.service import OnboardingService

from .media_tokens import WebMediaTokenRepository
from .rebuild_previews import WebRebuildPreviewRepository


class WebWorkflowScope(Protocol):
    def __enter__(self) -> WebWorkflowScope: ...

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None: ...

    def get(self, dependency: object) -> Any: ...


class WebApplicationContainer(Protocol):
    def __call__(self, context: dict[type, object]) -> WebWorkflowScope: ...

    def get(self, dependency: object) -> Any: ...


class WebScopedContainer(Protocol):
    parent_container: WebApplicationContainer | None

    def get(self, dependency: object) -> Any: ...


@dataclass(frozen=True)
class WebRequestDependencies:
    app_config: AppConfig
    bot_config: BotConfig
    web_config: WebConfig
    target_defaults: StudyTargetDefaults
    profiles: StudyProfileRepository
    target_lifecycle: StudyTargetLifecycleService
    identities: UserIdentityRepository
    runtimes: AnkiRuntimeRepository
    accounts: AnkiAccountRepository
    targets: StudyTargetRepository
    sync_queue: AnkiUserSyncQueue
    sync_worker: AnkiUserSyncWorkerService
    registration_config: RegistrationConfig
    registration: RegistrationRepository
    registration_lifecycle: RegistrationLifecycleService
    registration_publication: RegistrationPublicationService
    operator_sessions: OperatorSessionRepository
    media_tokens: WebMediaTokenRepository
    rebuild_previews: WebRebuildPreviewRepository
    anki_gateway_client_factory: AnkiGatewayClientFactory
    onboarding_requests: OnboardingRequestReader
    onboarding_service: OnboardingService
    user_administration: UserAdministrationService
    identity_migration: DiscordIdentityMigrationService
    onboarding_decisions: OnboardingDecisionService
    settings_transfer: UserSettingsTransferService
    sync_administration: SyncAdministrationService
    target_administration: TargetAdministrationService
    acting_user_administration: ActingUserAdministrationService
    audio_refresh: AudioRefreshReader
    application_container: WebApplicationContainer


def web_dependencies(connection: HTTPConnection) -> WebRequestDependencies:
    """Resolve typed web services from the current Dishka request scope."""

    request_container = _request_container(connection)
    application_container = request_container.parent_container
    if application_container is None:
        raise RuntimeError("web request container has no application parent")
    return WebRequestDependencies(
        app_config=request_container.get(AppConfig),
        bot_config=request_container.get(BotConfig),
        web_config=request_container.get(WebConfig),
        target_defaults=request_container.get(StudyTargetDefaults),
        profiles=request_container.get(StudyProfileRepository),
        target_lifecycle=request_container.get(StudyTargetLifecycleService),
        identities=request_container.get(UserIdentityRepository),
        runtimes=request_container.get(AnkiRuntimeRepository),
        accounts=request_container.get(AnkiAccountRepository),
        targets=request_container.get(StudyTargetRepository),
        sync_queue=request_container.get(AnkiUserSyncQueue),
        sync_worker=request_container.get(AnkiUserSyncWorkerService),
        registration_config=request_container.get(RegistrationConfig),
        registration=request_container.get(RegistrationRepository),
        registration_lifecycle=request_container.get(RegistrationLifecycleService),
        registration_publication=request_container.get(
            RegistrationPublicationService
        ),
        operator_sessions=request_container.get(OperatorSessionRepository),
        media_tokens=request_container.get(WebMediaTokenRepository),
        rebuild_previews=request_container.get(WebRebuildPreviewRepository),
        anki_gateway_client_factory=request_container.get(AnkiGatewayClientFactory),
        onboarding_requests=request_container.get(OnboardingRequestReader),
        onboarding_service=request_container.get(OnboardingService),
        user_administration=request_container.get(UserAdministrationService),
        identity_migration=request_container.get(
            DiscordIdentityMigrationService
        ),
        onboarding_decisions=request_container.get(OnboardingDecisionService),
        settings_transfer=request_container.get(UserSettingsTransferService),
        sync_administration=request_container.get(SyncAdministrationService),
        target_administration=request_container.get(
            TargetAdministrationService
        ),
        acting_user_administration=request_container.get(
            ActingUserAdministrationService
        ),
        audio_refresh=request_container.get(AudioRefreshReader),
        application_container=application_container,
    )


def _request_container(connection: HTTPConnection) -> WebScopedContainer:
    container = getattr(connection.state, "dishka_container", None)
    if container is None:
        raise RuntimeError("web request requires Dishka request middleware")
    return cast(WebScopedContainer, container)
