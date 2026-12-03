"""Immutable configuration values for user onboarding."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OnboardingConfig:
    """Public self-service onboarding settings."""

    host: str
    port: int
    public_base_url: str
    claim_ttl_seconds: int
    browser_session_ttl_seconds: int
    self_service_enabled: bool

    @property
    def enabled(self) -> bool:
        return bool(self.public_base_url)
