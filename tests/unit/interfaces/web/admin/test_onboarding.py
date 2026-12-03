"""Tests for trusted onboarding decision routes."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationConflictError
from anki_builder_app.interfaces.web.admin import onboarding
from tests.helpers.web_admin import admin_dependencies, admin_request

ACTOR = AdministrationActor.trusted_web_session("admin-session")


class OnboardingAdministrationRouteTests(unittest.TestCase):
    def test_pause_and_resume_use_trusted_actor(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.onboarding_decisions.set_admission_paused.side_effect = [True, False]
        with (
            patch.object(onboarding, "web_dependencies", return_value=dependencies),
            patch.object(onboarding, "administration_actor", return_value=ACTOR),
        ):
            paused = onboarding.set_onboarding_admission(request, "pause")
            resumed = onboarding.set_onboarding_admission(request, "resume")
            invalid = onboarding.set_onboarding_admission(request, "delete")

        self.assertEqual(
            dependencies.onboarding_decisions.set_admission_paused.call_args_list[0].kwargs,
            {"actor": ACTOR, "paused": True},
        )
        self.assertEqual(
            dependencies.onboarding_decisions.set_admission_paused.call_args_list[1].kwargs,
            {"actor": ACTOR, "paused": False},
        )
        self.assertIn("paused", paused.headers["location"])
        self.assertIn("resumed", resumed.headers["location"])
        self.assertIn("Unknown", invalid.headers["location"])

    def test_approve_and_deny_record_trusted_session_actor(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.onboarding_decisions.approve.return_value = SimpleNamespace(
            discord_user_id=22
        )
        dependencies.onboarding_decisions.deny.return_value = SimpleNamespace(
            discord_user_id=22
        )
        with (
            patch.object(
                onboarding,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                onboarding,
                "administration_actor",
                return_value=ACTOR,
            ),
        ):
            approved = onboarding.approve_onboarding_request(request, 7)
            denied = onboarding.deny_onboarding_request(request, 7)

        dependencies.onboarding_decisions.approve.assert_called_once_with(
            actor=ACTOR,
            subject_app_user_id=7,
        )
        dependencies.onboarding_decisions.deny.assert_called_once_with(
            actor=ACTOR,
            subject_app_user_id=7,
        )
        self.assertIn("Approved+Anki+setup", approved.headers["location"])
        self.assertIn("Denied+Anki+setup", denied.headers["location"])

    def test_expected_decision_failure_is_safely_mapped(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.onboarding_decisions.approve.side_effect = (
            AdministrationConflictError("request already completed")
        )
        with (
            patch.object(
                onboarding,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(
                onboarding,
                "administration_actor",
                return_value=ACTOR,
            ),
        ):
            response = onboarding.approve_onboarding_request(request, 7)

        self.assertIn("Approval+failed", response.headers["location"])
        self.assertIn("already+completed", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
