"""Dishka providers for trusted administrator application services."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import sys
import time

from dishka import Provider, Scope, provide

from anki_builder_app.administration.identity import (
    DiscordIdentityMigrationService,
)
from anki_builder_app.administration.legacy_tags import LegacyTagCleanupService
from anki_builder_app.administration.acting import (
    ActingUserAdministrationService,
)
from anki_builder_app.administration.onboarding import (
    OnboardingDecisionService,
)
from anki_builder_app.administration.profile_recovery import ProfileRecoveryService
from anki_builder_app.administration.profile_recovery_snapshot import (
    ProfileRecoverySnapshotReader,
    SqliteProfileRecoverySnapshotReader,
)
from anki_builder_app.administration.study_target_clone import StudyTargetCloneService
from anki_builder_app.administration.settings import (
    UserSettingsTransferService,
)
from anki_builder_app.administration.sync import SyncAdministrationService
from anki_builder_app.administration.targets import TargetAdministrationService
from anki_builder_app.administration.users import UserAdministrationService
from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.observability.audit import AuditEventSink
from anki_builder_app.configuration.runtime import AppConfig, BotConfig
from anki_builder_app.deck_content.templates import CardTemplateRegistry
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService
from anki_builder_app.study_targets.ports import StudyTargetRuntimeCleanup
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory
from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)


@dataclass
class _StudyTargetCloneProgress:
    started_at: float = field(default_factory=time.monotonic)

    def __call__(self, phase: str, completed: int, total: int) -> None:
        elapsed = max(time.monotonic() - self.started_at, 0.0)
        rate = completed / elapsed if completed > 0 and elapsed > 0 else 0.0
        print(
            json.dumps(
                {
                    "clone_progress": {
                        "completed": completed,
                        "elapsed_seconds": round(elapsed, 3),
                        "phase": phase,
                        "rate_per_second": round(rate, 3),
                        "total": total,
                    }
                },
                sort_keys=True,
            ),
            file=sys.stderr,
            flush=True,
        )


class AdministrationProvider(Provider):
    """Provide application-scoped trusted-administration workflows."""

    @provide(scope=Scope.APP)
    def user_administration(
        self,
        identities: UserIdentityRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        audit: AuditEventSink,
        runtime_cleanup: StudyTargetRuntimeCleanup,
    ) -> UserAdministrationService:
        return UserAdministrationService(
            identities=identities,
            unit_of_work=unit_of_work,
            audit=audit,
            runtime_cleanup=runtime_cleanup,
        )

    @provide(scope=Scope.APP)
    def identity_migration(
        self,
        unit_of_work: CanonicalUnitOfWorkFactory,
        audit: AuditEventSink,
    ) -> DiscordIdentityMigrationService:
        return DiscordIdentityMigrationService(
            unit_of_work=unit_of_work,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def onboarding_decisions(
        self,
        unit_of_work: CanonicalUnitOfWorkFactory,
        audit: AuditEventSink,
    ) -> OnboardingDecisionService:
        return OnboardingDecisionService(
            unit_of_work=unit_of_work,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def sync_administration(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        worker: AnkiUserSyncWorkerService,
        audit: AuditEventSink,
    ) -> SyncAdministrationService:
        return SyncAdministrationService(
            identities=identities,
            accounts=accounts,
            profiles=profiles,
            unit_of_work=unit_of_work,
            worker=worker,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def profile_recovery(
        self,
        config: AppConfig,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        snapshot_reader: ProfileRecoverySnapshotReader,
        audit: AuditEventSink,
    ) -> ProfileRecoveryService:
        return ProfileRecoveryService(
            destination_runtime_id=config.profile_recovery_destination_runtime_id,
            identities=identities,
            accounts=accounts,
            profiles=profiles,
            unit_of_work=unit_of_work,
            gateway=gateway,
            snapshot_reader=snapshot_reader,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def profile_recovery_snapshot_reader(
        self,
    ) -> ProfileRecoverySnapshotReader:
        return SqliteProfileRecoverySnapshotReader()

    @provide(scope=Scope.APP)
    def study_target_clone(
        self,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        audit: AuditEventSink,
        config: AppConfig,
    ) -> StudyTargetCloneService:
        return StudyTargetCloneService(
            unit_of_work=unit_of_work,
            gateway=gateway,
            audit=audit,
            operation_root=(
                config.paths.runtime_root / "operations" / "study-target-clones"
            ),
            session_batch_size=250,
            progress=_StudyTargetCloneProgress(),
        )

    @provide(scope=Scope.APP)
    def legacy_tag_cleanup(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        card_templates: CardTemplateRegistry,
        gateway: AnkiGatewayClientFactory,
        audit: AuditEventSink,
    ) -> LegacyTagCleanupService:
        return LegacyTagCleanupService(
            identities=identities,
            accounts=accounts,
            profiles=profiles,
            card_templates=card_templates,
            gateway=gateway,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def settings_transfer(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        runtimes: AnkiRuntimeRepository,
        profiles: StudyProfileRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        provisioner: StudyTargetProvisioner,
        bot_config: BotConfig,
        target_defaults: StudyTargetDefaults,
        audit: AuditEventSink,
    ) -> UserSettingsTransferService:
        return UserSettingsTransferService(
            identities=identities,
            accounts=accounts,
            runtimes=runtimes,
            profiles=profiles,
            unit_of_work=unit_of_work,
            gateway=gateway,
            provisioner=provisioner,
            bot_config=bot_config,
            target_defaults=target_defaults,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def acting_user_administration(
        self,
        identities: UserIdentityRepository,
        sessions: OperatorSessionRepository,
        audit: AuditEventSink,
    ) -> ActingUserAdministrationService:
        return ActingUserAdministrationService(
            identities=identities,
            sessions=sessions,
            audit=audit,
        )

    @provide(scope=Scope.APP)
    def target_administration(
        self,
        lifecycle: StudyTargetLifecycleService,
    ) -> TargetAdministrationService:
        return TargetAdministrationService(lifecycle)
