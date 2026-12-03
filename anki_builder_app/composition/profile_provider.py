"""Dishka providers for profile persistence and profile-scoped Anki access."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from dishka import Provider, Scope, alias, provide

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiOperationAccessMode,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.admission import AnkiAdmissionWaitBudget
from anki_builder_app.anki_runtime.repository_session import (
    GatewayAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.repository import (
    SqliteAnkiUserSyncQueueRepository,
)
from anki_builder_app.user_sync.workflow import AnkiUserSyncWorkflow
from anki_builder_app.user_sync.status import UserSyncStatusService
from anki_builder_app.user_sync.status_repository import SqliteUserSyncStatusReader
from anki_builder_app.interfaces.discord.workflows.sync_feedback import DiscordSyncFeedback
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.configuration.runtime import (
    AppConfig,
    BotConfig,
)
from anki_builder_app.deck_content.templates import CardTemplate, CardTemplateRegistry
from anki_builder_app.deck_content.note_types import AnkiNoteTypeRegistry
from anki_builder_app.deck_content.repository_sessions import (
    AnkiNoteRepositorySessionFactory,
    ReadOnlyAnkiNoteRepositorySessionFactory,
)
from anki_builder_app.discord_routing import (
    DiscordServerRoutingRepository,
    DiscordServerRoutingService,
    SqliteDiscordServerRoutingRepository,
)
from anki_builder_app.interfaces.discord.workflows.anki_profiles import (
    AnkiRuntimeProfileWorkflow,
)
from anki_builder_app.external.http import ExternalHttpClient
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.libs.anki_connect import AnkiClientProtocol
from anki_builder_app.libs.anki_connect.repository import AnkiNoteRepository
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
)
from anki_builder_app.user_onboarding.repository import OnboardingRepository
from anki_builder_app.user_onboarding.config import OnboardingConfig
from anki_builder_app.user_onboarding.ports import (
    OnboardingBrowserRepository,
    OnboardingRequestReader,
    OnboardingWorkflowRepository,
)
from anki_builder_app.user_onboarding.service import OnboardingService
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.repository import (
    CanonicalStudyProfileRepository,
)
from anki_builder_app.study_profiles.resolution import StudyProfileResolver
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.filesystem import (
    FilesystemStudyTargetRuntimeCleanup,
)
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService
from anki_builder_app.study_targets.ports import (
    StudyTargetRepository,
    StudyTargetRuntimeCleanup,
)
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.account_repository import (
    SqliteAnkiAccountRepository,
)
from anki_builder_app.users.identity_repository import (
    SqliteUserIdentityRepository,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWorkFactory,
    SqliteCanonicalUnitOfWorkFactory,
)

from .context import AnkiRequestOperationIdentity, DiscordRequestContext


class ProfileProvider(Provider):
    """Provide profile storage, resolution, account sync, and Anki access."""

    @provide(scope=Scope.APP)
    def user_sync_status(self, database: RuntimeDatabase) -> UserSyncStatusService:
        return UserSyncStatusService(SqliteUserSyncStatusReader(database))

    @provide(scope=Scope.APP)
    def discord_sync_feedback(self, statuses: UserSyncStatusService) -> DiscordSyncFeedback:
        return DiscordSyncFeedback(statuses)

    anki_user_sync_queue = alias(
        SqliteAnkiUserSyncQueueRepository,
        provides=AnkiUserSyncQueue,
    )
    onboarding_workflow_repository = alias(
        OnboardingRepository,
        provides=OnboardingWorkflowRepository,
    )
    onboarding_browser_repository = alias(
        OnboardingRepository,
        provides=OnboardingBrowserRepository,
    )
    onboarding_request_reader = alias(
        OnboardingRepository,
        provides=OnboardingRequestReader,
    )
    discord_server_routing_repository = alias(
        SqliteDiscordServerRoutingRepository,
        provides=DiscordServerRoutingRepository,
    )

    @provide(scope=Scope.APP)
    def runtime_database(self, config: AppConfig) -> RuntimeDatabase:
        """Return the validated canonical runtime database."""

        return RuntimeDatabase.initialize(
            config.paths.runtime_root / "profiles.sqlite3"
        )

    @provide(scope=Scope.APP)
    def user_identity_repository(
        self,
        database: RuntimeDatabase,
    ) -> UserIdentityRepository:
        return SqliteUserIdentityRepository(database)

    @provide(scope=Scope.APP)
    def anki_runtime_repository(
        self,
        database: RuntimeDatabase,
    ) -> AnkiRuntimeRepository:
        return SqliteAnkiRuntimeRepository(database)

    @provide(scope=Scope.APP)
    def anki_account_repository(
        self,
        database: RuntimeDatabase,
    ) -> AnkiAccountRepository:
        return SqliteAnkiAccountRepository(database)

    @provide(scope=Scope.APP)
    def study_target_repository(
        self,
        database: RuntimeDatabase,
    ) -> StudyTargetRepository:
        return SqliteStudyTargetRepository(database)

    @provide(scope=Scope.APP)
    def sqlite_discord_server_routing_repository(
        self,
        database: RuntimeDatabase,
    ) -> SqliteDiscordServerRoutingRepository:
        return SqliteDiscordServerRoutingRepository(database)

    @provide(scope=Scope.APP)
    def discord_server_routing_service(
        self,
        repository: DiscordServerRoutingRepository,
    ) -> DiscordServerRoutingService:
        return DiscordServerRoutingService(repository)

    @provide(scope=Scope.APP)
    def canonical_unit_of_work_factory(
        self,
        database: RuntimeDatabase,
    ) -> CanonicalUnitOfWorkFactory:
        return SqliteCanonicalUnitOfWorkFactory(database)

    @provide(scope=Scope.APP)
    def profile_repository(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        targets: StudyTargetRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
    ) -> StudyProfileRepository:
        """Return runtime profiles backed by canonical user persistence."""

        return CanonicalStudyProfileRepository(
            identities,
            accounts,
            targets,
            unit_of_work,
        )

    @provide(scope=Scope.APP)
    def anki_user_sync_queue_repository(
        self,
        database: RuntimeDatabase,
    ) -> SqliteAnkiUserSyncQueueRepository:
        """Return the SQLite-backed user sync queue repository."""

        return SqliteAnkiUserSyncQueueRepository(database)

    @provide(scope=Scope.APP)
    def anki_user_sync_workflow(
        self,
        accounts: AnkiAccountRepository,
        repository: StudyProfileRepository,
        queue: AnkiUserSyncQueue,
    ) -> AnkiUserSyncWorkflow:
        """Return the app-scoped user sync enqueue workflow."""

        return AnkiUserSyncWorkflow(
            accounts=accounts,
            profiles=repository,
            queue=queue,
        )

    @provide(scope=Scope.APP)
    def study_target_provisioner(
        self,
        card_templates: CardTemplateRegistry,
        note_types: AnkiNoteTypeRegistry,
    ) -> StudyTargetProvisioner:
        """Return physical Anki provisioning for study targets."""

        return StudyTargetProvisioner(
            card_templates=card_templates,
            note_types=note_types,
        )

    @provide(scope=Scope.APP)
    def study_target_defaults(self, config: AppConfig) -> StudyTargetDefaults:
        """Project configured language defaults into the target boundary."""

        return config.study_target_defaults

    @provide(scope=Scope.APP)
    def study_target_runtime_cleanup(
        self,
        config: AppConfig,
    ) -> StudyTargetRuntimeCleanup:
        """Return best-effort cleanup for disposable target runtime state."""

        return FilesystemStudyTargetRuntimeCleanup(config.paths)

    @provide(scope=Scope.APP)
    def study_target_lifecycle_service(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        repository: StudyProfileRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        provisioner: StudyTargetProvisioner,
        audit_logger: AuditEventSink,
        runtime_cleanup: StudyTargetRuntimeCleanup,
        target_defaults: StudyTargetDefaults,
    ) -> StudyTargetLifecycleService:
        """Return the shared target creation and deletion boundary."""

        return StudyTargetLifecycleService(
            identities=identities,
            accounts=accounts,
            profiles=repository,
            unit_of_work=unit_of_work,
            gateway=gateway,
            provisioner=provisioner,
            audit_logger=audit_logger,
            runtime_cleanup=runtime_cleanup,
            target_defaults=target_defaults,
        )

    @provide(scope=Scope.APP)
    def onboarding_repository(
        self,
        database: RuntimeDatabase,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        queue: SqliteAnkiUserSyncQueueRepository,
    ) -> OnboardingRepository:
        return OnboardingRepository(
            database,
            identities,
            accounts,
            queue,
        )

    @provide(scope=Scope.APP)
    def onboarding_service(
        self,
        repository: OnboardingWorkflowRepository,
        accounts: AnkiAccountRepository,
        queue: AnkiUserSyncQueue,
        unit_of_work: CanonicalUnitOfWorkFactory,
        onboarding_config: OnboardingConfig,
        bot_config: BotConfig,
        target_defaults: StudyTargetDefaults,
    ) -> OnboardingService:
        return OnboardingService(
            repository=repository,
            accounts=accounts,
            queue=queue,
            unit_of_work=unit_of_work,
            onboarding_config=onboarding_config,
            bot_config=bot_config,
            target_defaults=target_defaults,
        )

    @provide(scope=Scope.REQUEST)
    def anki_runtime_profile_workflow(
        self,
        gateway: AnkiGatewayClientFactory,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        context: DiscordRequestContext,
    ) -> AnkiRuntimeProfileWorkflow:
        """Return actor-scoped runtime Anki profile debug operations."""

        return AnkiRuntimeProfileWorkflow(
            gateway=gateway,
            identities=identities,
            accounts=accounts,
            context=context,
        )

    @provide(scope=Scope.APP)
    def profile_resolver(
        self,
        repository: StudyProfileRepository,
        config: BotConfig,
    ) -> StudyProfileResolver:
        """Return the profile resolver with configured defaults."""

        return StudyProfileResolver(
            repository, fallback_profile=default_study_profile(config)
        )

    @provide(scope=Scope.REQUEST)
    def study_profile(
        self,
        resolver: StudyProfileResolver,
        context: DiscordRequestContext,
        provider_logger: ProviderEventSink,
    ) -> StudyProfile:
        """Return the active profile for one request."""

        profile = resolver.resolve(context.to_profile_context())
        provider_logger.record(
            "profile.resolved",
            context=ProviderEventContext(
                profile_id=profile.profile_id,
                language_pack_id=profile.language_pack_id,
                card_template_id=profile.card_template_id,
                provider_id="study_profile_resolver",
                user_id=context.user_id,
                guild_id=context.guild_id,
                channel_id=context.channel_id,
            ),
            details={
                "deck_name": profile.deck_name,
                "lookup_deck_name": profile.resolved_lookup_deck_name,
                "model_name": profile.model_name,
                "source_language": profile.source_language,
                "target_language": profile.target_language,
                "is_default": profile.is_default,
            },
        )
        return profile

    @provide(scope=Scope.REQUEST)
    def anki_request_operation_identity(
        self,
        context: DiscordRequestContext,
    ) -> AnkiRequestOperationIdentity:
        """Resolve one operation id for the complete request scope."""

        return AnkiRequestOperationIdentity(
            operation_id=context.request_id or new_operation_id()
        )

    @provide(scope=Scope.REQUEST)
    def anki_admission_budget(
        self, context: DiscordRequestContext
    ) -> AnkiAdmissionWaitBudget:
        """Keep Add waiting state and progress within its explicit request scope."""

        return AnkiAdmissionWaitBudget(
            retry_enabled=context.admission_wait_enabled,
            progress=context.admission_progress,
        )

    @provide(scope=Scope.REQUEST)
    def anki_session_client(
        self,
        operation: AnkiOperationContext,
        gateway: AnkiGatewayClientFactory,
        admission: AnkiAdmissionWaitBudget,
    ) -> Iterator[AnkiClientProtocol]:
        """Yield one gateway-fenced client for the request without provisioning."""

        with gateway.open_session(operation, admission=admission) as client:
            yield client

    @provide(scope=Scope.REQUEST)
    def anki_operation_context(
        self,
        profile: StudyProfile,
        context: DiscordRequestContext,
        operation_identity: AnkiRequestOperationIdentity,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        access_policy: AnkiAccessPolicy,
    ) -> AnkiOperationContext:
        """Resolve authorized physical Anki ownership without acquiring its lane."""

        access_policy.ensure_can_access(context=context, profile=profile)
        app_user_id: int | None = None
        if profile.owner_user_id is not None:
            app_user = identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(profile.owner_user_id),
            )
            app_user_id = app_user.id if app_user is not None else None
        account = (
            accounts.account_for_user(app_user_id)
            if app_user_id is not None
            else None
        )
        if account is None:
            raise PermissionError("Anki access requires an owned account.")
        if account.registration_status != "registered":
            raise PermissionError(
                "Anki access requires completed account registration."
            )
        return AnkiOperationContext(
            operation_id=operation_identity.operation_id,
            operation_name=context.operation_name,
            runtime_id=profile.anki_runtime_id,
            profile_name=account.anki_profile_name,
            account_id=account.account_id,
            app_user_id=app_user_id,
            actor_user_id=context.user_id,
            profile_id=profile.profile_id,
            priority=context.operation_priority,
            profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            profile_sync_state=account.required_sync_state(),
        )

    @provide(scope=Scope.REQUEST)
    def anki_note_repository_session_factory(
        self,
        profile: StudyProfile,
        card_template: CardTemplate,
        gateway: AnkiGatewayClientFactory,
        operation: AnkiOperationContext,
        audit_logger: AuditEventSink,
        audit_context: AuditContext,
        config: BotConfig,
        admission: AnkiAdmissionWaitBudget,
    ) -> AnkiNoteRepositorySessionFactory:
        """Return the explicit boundary for bounded Anki critical sections."""

        return GatewayAnkiNoteRepositorySessionFactory(
            profile=profile,
            card_template=card_template,
            gateway=gateway,
            operation=operation,
            audit_logger=audit_logger,
            audit_context=audit_context,
            sync_after_write=config.anki_sync_after_write,
            admission=admission,
        )

    @provide(scope=Scope.REQUEST)
    def read_only_anki_repository_sessions(
        self,
        profile: StudyProfile,
        card_template: CardTemplate,
        gateway: AnkiGatewayClientFactory,
        operation: AnkiOperationContext,
        audit_logger: AuditEventSink,
        audit_context: AuditContext,
        admission: AnkiAdmissionWaitBudget,
    ) -> ReadOnlyAnkiNoteRepositorySessionFactory:
        return GatewayAnkiNoteRepositorySessionFactory(
            profile=profile, card_template=card_template, gateway=gateway,
            operation=replace(operation, access_mode=AnkiOperationAccessMode.READ_ONLY),
            audit_logger=audit_logger, audit_context=audit_context,
            sync_after_write=False, admission=admission,
        )

    @provide(scope=Scope.REQUEST)
    def anki_note_repository(
        self,
        profile: StudyProfile,
        client: AnkiClientProtocol,
        card_template: CardTemplate,
        config: BotConfig,
        audit_logger: AuditEventSink,
        audit_context: AuditContext,
        operation: AnkiOperationContext,
    ) -> AnkiNoteRepository:
        """Return profile-scoped Anki operations."""

        return AnkiNoteRepository(
            profile=profile,
            client=client,
            required_fields=card_template.required_fields,
            note_key_field=card_template.note_key_field,
            audit_logger=audit_logger,
            audit_context=audit_context,
            operation_context=operation,
            operation_id=operation.operation_id,
            sync_after_write=config.anki_sync_after_write,
        )

    @provide(scope=Scope.APP)
    def anki_gateway_client_factory(
        self,
        config: BotConfig,
        http_client: ExternalHttpClient,
    ) -> AnkiGatewayClientFactory:
        """Return the only app-facing factory for serialized Anki sessions."""

        return AnkiGatewayClientFactory(
            gateway_url=config.anki_gateway_url,
            http_client=http_client,
            timeout_seconds=config.anki_connect_timeout_seconds,
            queue_timeout_seconds=config.anki_gateway_queue_timeout_seconds,
            dry_run=config.anki_dry_run,
        )
