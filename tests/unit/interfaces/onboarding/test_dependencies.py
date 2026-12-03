"""Tests for typed onboarding request dependencies."""

from __future__ import annotations

from types import SimpleNamespace
import unittest

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.interfaces.onboarding.dependencies import (
    onboarding_dependencies,
)
from anki_builder_app.user_onboarding.ports import OnboardingBrowserRepository
from anki_builder_app.user_onboarding.service import OnboardingService
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.user_onboarding.config import OnboardingConfig


class OnboardingDependencyTests(unittest.TestCase):
    def test_requires_request_container(self) -> None:
        connection = SimpleNamespace(state=SimpleNamespace())

        with self.assertRaisesRegex(RuntimeError, "Dishka"):
            onboarding_dependencies(connection)

    def test_resolves_complete_typed_boundary(self) -> None:
        values = {
            OnboardingConfig: object(),
            StudyTargetDefaults: object(),
            OnboardingService: object(),
            OnboardingBrowserRepository: object(),
            RegistrationConfig: object(),
            RegistrationRepository: object(),
            RegistrationLifecycleService: object(),
            StudyTargetRepository: object(),
            AnkiGatewayClientFactory: object(),
        }
        container = _Container(values)
        connection = SimpleNamespace(
            state=SimpleNamespace(dishka_container=container)
        )

        dependencies = onboarding_dependencies(connection)

        self.assertIs(dependencies.config, values[OnboardingConfig])
        self.assertIs(dependencies.onboarding, values[OnboardingService])
        self.assertIs(
            dependencies.browser_sessions,
            values[OnboardingBrowserRepository],
        )
        self.assertIs(
            dependencies.registration_config,
            values[RegistrationConfig],
        )
        self.assertIs(dependencies.registration, values[RegistrationRepository])
        self.assertIs(
            dependencies.registration_lifecycle,
            values[RegistrationLifecycleService],
        )
        self.assertIs(
            dependencies.target_defaults,
            values[StudyTargetDefaults],
        )
        self.assertIs(dependencies.targets, values[StudyTargetRepository])
        self.assertIs(dependencies.gateway, values[AnkiGatewayClientFactory])
        self.assertEqual(container.requests, list(values))


class _Container:
    def __init__(self, values: dict[type, object]) -> None:
        self.values = values
        self.requests: list[type] = []

    def get(self, dependency: type):
        self.requests.append(dependency)
        return self.values[dependency]


if __name__ == "__main__":
    unittest.main()
