"""Tests for the Discord onboarding command."""

from __future__ import annotations

import unittest

from anki_builder_app.interfaces.discord.commands.setup import _setup
from anki_builder_app.user_onboarding.models import OnboardingLinkResult
from anki_builder_app.user_onboarding.service import OnboardingService


class SetupCommandTests(unittest.TestCase):
    def test_formats_private_claim_link_from_onboarding_service(self) -> None:
        service = _Service(
            OnboardingLinkResult(
                "Open this private Tailnet link.",
                "http://onboarding/claim/token",
            )
        )

        message = _setup(_Container(service), 123, "Study User")

        self.assertEqual(
            message,
            "Open this private Tailnet link.\nhttp://onboarding/claim/token",
        )
        self.assertEqual(service.calls, [(123, "Study User")])

    def test_returns_status_without_an_empty_link_line(self) -> None:
        service = _Service(OnboardingLinkResult("Awaiting approval."))

        message = _setup(_Container(service), 123, "Study User")

        self.assertEqual(message, "Awaiting approval.")


class _Service:
    def __init__(self, result: OnboardingLinkResult) -> None:
        self.result = result
        self.calls: list[tuple[int, str]] = []

    def request_link(
        self,
        *,
        discord_user_id: int,
        display_name: str,
    ) -> OnboardingLinkResult:
        self.calls.append((discord_user_id, display_name))
        return self.result


class _Container:
    def __init__(self, service: _Service) -> None:
        self.service = service

    def get(self, dependency_type):
        if dependency_type is OnboardingService:
            return self.service
        raise LookupError(dependency_type)


if __name__ == "__main__":
    unittest.main()
