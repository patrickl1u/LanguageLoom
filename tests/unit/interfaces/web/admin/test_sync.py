"""Tests for trusted sync administration routes."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import AdministrationBusyError
from anki_builder_app.interfaces.web.admin import sync
from tests.helpers.web_admin import admin_dependencies, admin_request

ACTOR = AdministrationActor.trusted_web_session("admin-session")


class SyncAdministrationRouteTests(unittest.TestCase):
    def test_enqueue_one_and_all_use_trusted_session_actor(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.sync_administration.enqueue_user.return_value = (
            SimpleNamespace(id="job-1")
        )
        dependencies.sync_administration.enqueue_all.return_value = (
            SimpleNamespace(id="job-1"),
            SimpleNamespace(id="job-2"),
        )
        with (
            patch.object(sync, "web_dependencies", return_value=dependencies),
            patch.object(sync, "administration_actor", return_value=ACTOR),
        ):
            one = sync.sync_admin_user(request, 22)
            all_users = sync.sync_all_registered_users(request)

        dependencies.sync_administration.enqueue_user.assert_called_once_with(
            actor=ACTOR,
            subject_discord_user_id=22,
        )
        dependencies.sync_administration.enqueue_all.assert_called_once_with(
            actor=ACTOR
        )
        self.assertIn("job+job-1", one.headers["location"])
        self.assertIn("2+registered", all_users.headers["location"])

    def test_run_queue_maps_expected_failure(self) -> None:
        request = admin_request()
        dependencies = admin_dependencies()
        dependencies.sync_administration.run_once.side_effect = (
            AdministrationBusyError("worker busy")
        )
        with (
            patch.object(sync, "web_dependencies", return_value=dependencies),
            patch.object(sync, "administration_actor", return_value=ACTOR),
        ):
            response = sync.run_sync_queue(request)

        self.assertIn("Queue+run+failed", response.headers["location"])
        self.assertIn("worker+busy", response.headers["location"])


if __name__ == "__main__":
    unittest.main()
