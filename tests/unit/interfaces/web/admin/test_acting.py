"""Tests for trusted acting-user routes."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.administration.errors import AdministrationNotFoundError
from anki_builder_app.interfaces.web.admin import acting
from tests.helpers.web_admin import admin_dependencies, admin_request


class ActingUserRouteTests(unittest.TestCase):
    def test_select_passes_session_identity(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        with (
            patch.object(acting, "web_dependencies", return_value=dependencies),
            patch.object(acting, "web_session_id", return_value="session"),
        ):
            response = acting.set_acting_user(request, "22")

        dependencies.acting_user_administration.select.assert_called_once_with(
            session_id="session",
            selected_discord_user_id=22,
        )
        self.assertIn("Acting+user+updated", response.headers["location"])

    def test_clear_passes_session_identity(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        with (
            patch.object(acting, "web_dependencies", return_value=dependencies),
            patch.object(acting, "web_session_id", return_value="session"),
        ):
            response = acting.clear_acting_user(request)

        dependencies.acting_user_administration.clear.assert_called_once_with(
            session_id="session",
        )
        self.assertIn("Acting+user+cleared", response.headers["location"])

    def test_clear_maps_expected_application_error(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.acting_user_administration.clear.side_effect = (
            AdministrationNotFoundError("session not found")
        )
        with (
            patch.object(acting, "web_dependencies", return_value=dependencies),
            patch.object(acting, "web_session_id", return_value="session"),
        ):
            response = acting.clear_acting_user(request)

        self.assertIn("session+not+found", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
