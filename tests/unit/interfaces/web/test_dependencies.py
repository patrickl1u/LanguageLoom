"""Tests for typed Dishka-backed web request dependencies."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.requests import Request

from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.worker import AnkiUserSyncWorkerService
from anki_builder_app.administration.acting import (
    ActingUserAdministrationService,
)
from anki_builder_app.administration.identity import (
    DiscordIdentityMigrationService,
)
from anki_builder_app.administration.onboarding import OnboardingDecisionService
from anki_builder_app.administration.settings import UserSettingsTransferService
from anki_builder_app.administration.sync import SyncAdministrationService
from anki_builder_app.administration.targets import TargetAdministrationService
from anki_builder_app.administration.users import UserAdministrationService
from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.audio_refresh.ports import AudioRefreshReader
from anki_builder_app.configuration.runtime import (
    AppConfig,
    BotConfig,
)
from anki_builder_app.interfaces.web.app import create_app
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.interfaces.web.dependencies import web_dependencies
from anki_builder_app.administration.operator_sessions import OperatorSessionRepository
from anki_builder_app.interfaces.web.media_tokens import WebMediaTokenRepository
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.publication import (
    RegistrationPublicationService,
)
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.interfaces.web.rebuild_previews import WebRebuildPreviewRepository
from anki_builder_app.user_onboarding.ports import OnboardingRequestReader
from anki_builder_app.user_onboarding.service import OnboardingService
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.lifecycle import StudyTargetLifecycleService
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
    UserIdentityRepository,
)


class WebDependencyTests(unittest.TestCase):
    def test_resolves_typed_services_from_request_container(self) -> None:
        values = {
            dependency: object()
            for dependency in (
                AppConfig,
                BotConfig,
                WebConfig,
                RegistrationConfig,
                StudyTargetDefaults,
                StudyProfileRepository,
                StudyTargetLifecycleService,
                UserIdentityRepository,
                AnkiRuntimeRepository,
                AnkiAccountRepository,
                StudyTargetRepository,
                AnkiUserSyncQueue,
                AnkiUserSyncWorkerService,
                RegistrationRepository,
                RegistrationLifecycleService,
                RegistrationPublicationService,
                OperatorSessionRepository,
                WebMediaTokenRepository,
                WebRebuildPreviewRepository,
                AnkiGatewayClientFactory,
                OnboardingRequestReader,
                OnboardingService,
                UserAdministrationService,
                DiscordIdentityMigrationService,
                OnboardingDecisionService,
                UserSettingsTransferService,
                SyncAdministrationService,
                TargetAdministrationService,
                ActingUserAdministrationService,
                AudioRefreshReader,
            )
        }
        application_container = _ApplicationContainer()
        request = _request()
        request.state.dishka_container = _RequestContainer(
            values,
            application_container,
        )

        dependencies = web_dependencies(request)

        self.assertIs(dependencies.app_config, values[AppConfig])
        self.assertIs(dependencies.bot_config, values[BotConfig])
        self.assertIs(dependencies.web_config, values[WebConfig])
        self.assertIs(
            dependencies.target_defaults,
            values[StudyTargetDefaults],
        )
        self.assertIs(
            dependencies.registration_config,
            values[RegistrationConfig],
        )
        self.assertIs(dependencies.profiles, values[StudyProfileRepository])
        self.assertIs(
            dependencies.target_lifecycle,
            values[StudyTargetLifecycleService],
        )
        self.assertIs(dependencies.identities, values[UserIdentityRepository])
        self.assertIs(dependencies.runtimes, values[AnkiRuntimeRepository])
        self.assertIs(dependencies.accounts, values[AnkiAccountRepository])
        self.assertIs(dependencies.targets, values[StudyTargetRepository])
        self.assertIs(dependencies.sync_queue, values[AnkiUserSyncQueue])
        self.assertIs(dependencies.sync_worker, values[AnkiUserSyncWorkerService])
        self.assertIs(dependencies.registration, values[RegistrationRepository])
        self.assertIs(
            dependencies.registration_lifecycle,
            values[RegistrationLifecycleService],
        )
        self.assertIs(
            dependencies.registration_publication,
            values[RegistrationPublicationService],
        )
        self.assertIs(dependencies.operator_sessions, values[OperatorSessionRepository])
        self.assertIs(dependencies.media_tokens, values[WebMediaTokenRepository])
        self.assertIs(
            dependencies.rebuild_previews,
            values[WebRebuildPreviewRepository],
        )
        self.assertIs(
            dependencies.anki_gateway_client_factory,
            values[AnkiGatewayClientFactory],
        )
        self.assertIs(
            dependencies.onboarding_requests,
            values[OnboardingRequestReader],
        )
        self.assertIs(
            dependencies.onboarding_service,
            values[OnboardingService],
        )
        self.assertIs(
            dependencies.user_administration,
            values[UserAdministrationService],
        )
        self.assertIs(
            dependencies.identity_migration,
            values[DiscordIdentityMigrationService],
        )
        self.assertIs(
            dependencies.onboarding_decisions,
            values[OnboardingDecisionService],
        )
        self.assertIs(
            dependencies.settings_transfer,
            values[UserSettingsTransferService],
        )
        self.assertIs(
            dependencies.sync_administration,
            values[SyncAdministrationService],
        )
        self.assertIs(
            dependencies.target_administration,
            values[TargetAdministrationService],
        )
        self.assertIs(
            dependencies.acting_user_administration,
            values[ActingUserAdministrationService],
        )
        self.assertIs(dependencies.application_container, application_container)
        self.assertIs(dependencies.audio_refresh, values[AudioRefreshReader])

    def test_rejects_missing_middleware_and_parent_container(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Dishka request middleware"):
            web_dependencies(_request())

        request = _request()
        request.state.dishka_container = _RequestContainer({}, None)
        with self.assertRaisesRegex(RuntimeError, "no application parent"):
            web_dependencies(request)

    def test_app_state_keeps_only_the_dishka_container(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(
            "os.environ",
            {
                "ANKI_BUILDER_RUNTIME_DIR": str(Path(temp_dir) / "runtime"),
                "ANKI_DRY_RUN": "true",
                "ANKI_SYNC_QUEUE_ENABLED": "false",
            },
            clear=False,
        ):
            canonical_user_adapters(
                Path(temp_dir) / "runtime" / "profiles.sqlite3"
            )
            app = create_app()
            container = app.state.dishka_container
            self.addCleanup(container.close)

        legacy_fields = {
            "app_config",
            "bot_config",
            "container",
            "operator_session_repository",
            "profile_repository",
            "registration_repository",
            "sync_queue_repository",
            "sync_worker",
            "user_repository",
            "web_config",
        }
        self.assertTrue(hasattr(app.state, "dishka_container"))
        self.assertEqual(legacy_fields.intersection(app.state._state), set())


class _ApplicationContainer:
    def __call__(self, context):
        del context
        raise AssertionError("not used")

    def get(self, dependency):
        raise AssertionError(dependency)


class _RequestContainer:
    def __init__(self, values, parent_container) -> None:
        self.values = values
        self.parent_container = parent_container

    def get(self, dependency):
        return self.values[dependency]


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "query_string": b"",
            "headers": [],
        }
    )


if __name__ == "__main__":
    unittest.main()
