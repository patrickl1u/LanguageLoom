"""Tests for trusted settings transfer routes."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from fastapi import UploadFile

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationNotFoundError
from anki_builder_app.interfaces.web.admin import settings
from tests.helpers.web_admin import admin_dependencies, admin_request

ACTOR = AdministrationActor.trusted_web_session("admin-session")


class SettingsAdministrationRouteTests(unittest.TestCase):
    def test_export_returns_named_json_attachment(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.settings_transfer.export.return_value = {"version": 1}
        with patch.object(
            settings,
            "web_dependencies",
            return_value=dependencies,
        ):
            response = settings.export_admin_user_settings(request, 22)

        self.assertEqual(json.loads(response.body), {"version": 1})
        self.assertIn(
            "anki-builder-user-22-settings.json",
            response.headers["content-disposition"],
        )

    def test_import_parses_json_and_uses_route_selected_user(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.settings_transfer.import_settings.return_value = 2
        upload = UploadFile(
            filename="settings.json",
            file=io.BytesIO(b'{"version": 1}'),
        )
        with (
            patch.object(
                settings,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(settings, "administration_actor", return_value=ACTOR),
        ):
            response = settings.import_admin_user_settings(
                request,
                22,
                upload,
            )

        dependencies.settings_transfer.import_settings.assert_called_once_with(
            actor=ACTOR,
            subject_discord_user_id=22,
            payload={"version": 1},
        )
        self.assertIn("Imported+2+profile", response.headers["location"])

    def test_invalid_json_and_expected_export_failure_are_safely_mapped(
        self,
    ) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        invalid = UploadFile(
            filename="settings.json",
            file=io.BytesIO(b"{"),
        )
        dependencies.settings_transfer.export.side_effect = (
            AdministrationNotFoundError("user not found")
        )
        with (
            patch.object(
                settings,
                "web_dependencies",
                return_value=dependencies,
            ),
            patch.object(settings, "administration_actor", return_value=ACTOR),
        ):
            import_response = settings.import_admin_user_settings(
                request,
                22,
                invalid,
            )
            export_response = settings.export_admin_user_settings(request, 22)

        self.assertIn("valid+UTF-8+JSON", import_response.headers["location"])
        self.assertIn("Settings+export+failed", export_response.headers["location"])


if __name__ == "__main__":
    unittest.main()
