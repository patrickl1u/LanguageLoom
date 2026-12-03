"""Dishka providers for the FastAPI web adapter."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)
from anki_builder_app.interfaces.web.media_tokens import WebMediaTokenRepository
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.publication import (
    RegistrationPublicationService,
)
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.sqlite_repository import (
    SqliteRegistrationRepository,
)
from anki_builder_app.interfaces.web.rebuild_previews import WebRebuildPreviewRepository
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.account_sync import AnkiAccountSyncService
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory


class WebProvider(Provider):
    """Provide application-scoped services used by web request dependencies."""

    @provide(scope=Scope.APP)
    def web_config(self, config: AppConfig) -> WebConfig:
        return config.web

    @provide(scope=Scope.APP)
    def registration_config(self, config: AppConfig) -> RegistrationConfig:
        return config.registration

    @provide(scope=Scope.APP)
    def media_token_repository(self) -> WebMediaTokenRepository:
        return WebMediaTokenRepository()

    @provide(scope=Scope.APP)
    def rebuild_preview_repository(self) -> Iterator[WebRebuildPreviewRepository]:
        repository = WebRebuildPreviewRepository()
        try:
            yield repository
        finally:
            repository.close()

    @provide(scope=Scope.APP)
    def registration_repository(
        self,
        config: RegistrationConfig,
        database: RuntimeDatabase,
    ) -> RegistrationRepository:
        repository = SqliteRegistrationRepository(
            database,
            session_ttl_seconds=config.session_ttl_seconds,
            waiting_capacity=config.waiting_capacity,
            waiting_presence_seconds=config.waiting_presence_seconds,
            turn_offer_seconds=config.turn_offer_seconds,
            max_new_entries_per_hour=config.max_new_entries_per_hour,
        )
        repository.seed_instances(config.instances)
        return repository

    @provide(scope=Scope.APP)
    def registration_lifecycle_service(
        self,
        repository: RegistrationRepository,
    ) -> RegistrationLifecycleService:
        return RegistrationLifecycleService(repository)

    @provide(scope=Scope.APP)
    def registration_publication_service(
        self,
        unit_of_work: CanonicalUnitOfWorkFactory,
        config: BotConfig,
    ) -> RegistrationPublicationService:
        return RegistrationPublicationService(unit_of_work, config)

    @provide(scope=Scope.APP)
    def operator_session_repository(
        self,
        database: RuntimeDatabase,
        identities: UserIdentityRepository,
    ) -> OperatorSessionRepository:
        return OperatorSessionRepository(database, identities)

    @provide(scope=Scope.APP)
    def sync_worker(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        queue: AnkiUserSyncQueue,
        account_sync: AnkiAccountSyncService,
        gateway: AnkiGatewayClientFactory,
    ) -> AnkiUserSyncWorkerService:
        return AnkiUserSyncWorkerService(
            identities=identities,
            accounts=accounts,
            profiles=profiles,
            queue=queue,
            account_sync=account_sync,
            gateway=gateway,
        )

    @provide(scope=Scope.APP)
    def account_sync_service(
        self,
        provisioner: StudyTargetProvisioner,
    ) -> AnkiAccountSyncService:
        return AnkiAccountSyncService(provisioner)
