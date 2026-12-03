"""Tests for thin trusted target lifecycle routes."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationForbiddenError
from anki_builder_app.interfaces.web.admin import targets
from tests.helpers.web_admin import admin_dependencies, admin_request

ACTOR = AdministrationActor.trusted_web_session("admin-session")


class TargetAdministrationRouteTests(unittest.TestCase):
    def test_delete_requires_exact_confirmation_and_calls_service(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.target_administration.delete.return_value = SimpleNamespace(
            profile=SimpleNamespace(
                profile_id="target-ja",
                deck_name="Japanese",
            )
        )
        with (
            patch.object(targets, "web_dependencies", return_value=dependencies),
            patch.object(targets, "administration_actor", return_value=ACTOR),
        ):
            rejected = targets.delete_admin_user_target(
                request,
                22,
                "target-ja",
                "wrong",
            )
            deleted = targets.delete_admin_user_target(
                request,
                22,
                "target-ja",
                "target-ja",
            )

        self.assertIn("confirm+target+deletion", rejected.headers["location"])
        dependencies.target_administration.delete.assert_called_once_with(
            actor=ACTOR,
            subject_discord_user_id=22,
            target_id="target-ja",
        )
        self.assertIn("Anki+deck+Japanese", deleted.headers["location"])

    def test_expected_delete_failure_is_safely_mapped(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.target_administration.delete.side_effect = (
            AdministrationForbiddenError("protected target")
        )
        with (
            patch.object(targets, "web_dependencies", return_value=dependencies),
            patch.object(targets, "administration_actor", return_value=ACTOR),
        ):
            response = targets.delete_admin_user_target(
                request,
                22,
                "target-ja",
                "target-ja",
            )

        self.assertIn("Target+deletion+failed", response.headers["location"])
        self.assertIn("protected+target", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
