"""Application-facing persistence contracts for onboarding."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.users import AnkiAccount

from .models import OnboardingBrowserSession, OnboardingRequest

if TYPE_CHECKING:
    from anki_builder_app.study_targets.defaults import LanguageProfileDefaults


class OnboardingWorkflowRepository(Protocol):
    """Persistence needed by onboarding application orchestration."""

    def request_access(
        self,
        *,
        discord_user_id: int,
        display_name: str,
    ) -> OnboardingRequest: ...

    def admission_paused(self) -> bool: ...

    def set_admission_paused(self, paused: bool) -> bool: ...

    def approve_self_service(self, *, app_user_id: int) -> OnboardingRequest: ...

    def issue_claim(
        self,
        *,
        app_user_id: int,
        ttl_seconds: int,
    ) -> str: ...

    def request_by_app_user_id(self, app_user_id: int) -> OnboardingRequest: ...

    def select_language(
        self,
        *,
        app_user_id: int,
        defaults: LanguageProfileDefaults,
        deck_name: str,
        anki_runtime_id: str,
    ) -> OnboardingRequest: ...

    def complete_registration_and_enqueue(
        self,
        *,
        app_user_id: int,
        registration_payload: object,
    ) -> tuple[AnkiAccount, AnkiUserSyncQueueJob]: ...


class OnboardingBrowserRepository(Protocol):
    """Capability and browser-session persistence used by onboarding HTTP."""

    def redeem_claim(
        self,
        token: str,
        *,
        session_ttl_seconds: int,
    ) -> OnboardingBrowserSession: ...

    def resolve_browser_session(
        self,
        cookie_value: str,
    ) -> OnboardingRequest | None: ...

    def validate_csrf(self, app_user_id: int, csrf_token: str) -> bool: ...


class OnboardingRequestReader(Protocol):
    """Read onboarding state for trusted administration."""

    def list_requests(self) -> tuple[OnboardingRequest, ...]: ...


class OnboardingDecisionRepository(Protocol):
    """Administrative approval and denial mutations."""

    def approve(
        self,
        *,
        app_user_id: int,
        approved_by_app_user_id: int | None,
    ) -> OnboardingRequest: ...

    def deny(
        self,
        *,
        app_user_id: int,
        approved_by_app_user_id: int | None,
    ) -> OnboardingRequest: ...


class OnboardingUnitOfWorkRepository(
    OnboardingWorkflowRepository,
    OnboardingDecisionRepository,
    Protocol,
):
    """All onboarding writes exposed on one canonical transaction."""
