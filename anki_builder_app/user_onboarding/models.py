"""Models for approved user onboarding."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OnboardingRequest:
    """Current onboarding projection for one canonical application user."""

    app_user_id: int
    discord_user_id: int
    display_name: str
    status: str
    selected_language_pack_id: str
    target_id: str
    sync_status: str
    sync_error: str


@dataclass(frozen=True, slots=True)
class OnboardingLinkResult:
    """Discord-facing onboarding status and optional one-time URL."""

    message: str
    url: str = ""


@dataclass(frozen=True, slots=True)
class OnboardingBrowserSession:
    """Capability-bound browser session returned after claim redemption."""

    request: OnboardingRequest
    cookie_value: str
    csrf_token: str
    max_age_seconds: int
