"""Tests for thin trusted-user administration routes."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationNotFoundError
from anki_builder_app.interfaces.web.admin import users
from tests.helpers.web_admin import admin_dependencies, admin_request

ACTOR = AdministrationActor.trusted_web_session("admin-session")


class UserAdministrationRouteTests(unittest.TestCase):
    def test_create_validates_input_and_calls_application_service(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        with (
            patch.object(users, "web_dependencies", return_value=dependencies),
            patch.object(users, "administration_actor", return_value=ACTOR),
        ):
            invalid = users.create_admin_user(request, "bad", "")
            saved = users.create_admin_user(request, "22", "Managed")

        self.assertIn("Invalid+user+id", invalid.headers["location"])
        dependencies.user_administration.save_user.assert_called_once_with(
            actor=ACTOR,
            subject_discord_user_id=22,
            display_name="Managed",
        )
        self.assertIn("User+22+saved", saved.headers["location"])

    def test_expected_service_failure_is_safely_mapped(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.user_administration.rename_user.side_effect = (
            AdministrationNotFoundError("managed user not found")
        )
        with (
            patch.object(users, "web_dependencies", return_value=dependencies),
            patch.object(users, "administration_actor", return_value=ACTOR),
        ):
            response = users.update_admin_user_name(request, 22, "Missing")

        self.assertIn("managed+user+not+found", response.headers["location"])

    def test_delete_requires_confirmation_and_clears_selected_cookie(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.user_administration.delete_user.return_value = (
            SimpleNamespace(app_user_id=7)
        )
        with (
            patch.object(users, "web_dependencies", return_value=dependencies),
            patch.object(users, "administration_actor", return_value=ACTOR),
            patch.object(users, "selected_web_app_user_id", return_value=7),
        ):
            rejected = users.delete_admin_user(request, 22, "wrong")
            deleted = users.delete_admin_user(request, 22, "22")

        self.assertIn("confirm+deletion", rejected.headers["location"])
        dependencies.user_administration.delete_user.assert_called_once()
        self.assertIn("anki_profile=", deleted.headers["set-cookie"])

    def test_identity_update_uses_trusted_session_actor(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        with (
            patch.object(users, "web_dependencies", return_value=dependencies),
            patch.object(users, "administration_actor", return_value=ACTOR),
        ):
            response = users.update_admin_user_discord_id(
                request,
                22,
                "33",
            )

        dependencies.identity_migration.migrate.assert_called_once_with(
            actor=ACTOR,
            old_discord_user_id=22,
            new_discord_user_id=33,
        )
        self.assertIn("22+-%3E+33", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
