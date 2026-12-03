"""Typed Dishka dependencies for Tailnet onboarding requests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, cast

from starlette.requests import HTTPConnection

from anki_builder_app.anki_runtime import AnkiGatewayClientFactory
from anki_builder_app.registration.config import RegistrationConfig
from anki_builder_app.registration.lifecycle import RegistrationLifecycleService
from anki_builder_app.registration.ports import RegistrationRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.user_onboarding.ports import OnboardingBrowserRepository
from anki_builder_app.user_onboarding.config import OnboardingConfig
from anki_builder_app.user_onboarding.service import OnboardingService


class _Container(Protocol):
    def get(self, dependency: object) -> Any: ...


@dataclass(frozen=True)
class OnboardingRequestDependencies:
    config: OnboardingConfig
    target_defaults: StudyTargetDefaults
    onboarding: OnboardingService
    browser_sessions: OnboardingBrowserRepository
    registration_config: RegistrationConfig
    registration: RegistrationRepository
    registration_lifecycle: RegistrationLifecycleService
    targets: StudyTargetRepository
    gateway: AnkiGatewayClientFactory


def onboarding_dependencies(
    connection: HTTPConnection,
) -> OnboardingRequestDependencies:
    container = getattr(connection.state, "dishka_container", None)
    if container is None:
        raise RuntimeError("onboarding request requires Dishka middleware")
    request_container = cast(_Container, container)
    return OnboardingRequestDependencies(
        config=request_container.get(OnboardingConfig),
        target_defaults=request_container.get(StudyTargetDefaults),
        onboarding=request_container.get(OnboardingService),
        browser_sessions=request_container.get(OnboardingBrowserRepository),
        registration_config=request_container.get(RegistrationConfig),
        registration=request_container.get(RegistrationRepository),
        registration_lifecycle=request_container.get(RegistrationLifecycleService),
        targets=request_container.get(StudyTargetRepository),
        gateway=request_container.get(AnkiGatewayClientFactory),
    )
