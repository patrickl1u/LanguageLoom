"""Tests for trusted acting-user administration."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from anki_builder_app.administration.acting import (
    ActingUserAdministrationService,
)
from anki_builder_app.administration.errors import AdministrationNotFoundError


class ActingUserAdministrationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.identities = MagicMock()
        self.sessions = MagicMock()
        self.audit = MagicMock()
        self.service = ActingUserAdministrationService(
            identities=self.identities,
            sessions=self.sessions,
            audit=self.audit,
        )

    def test_selects_active_user_and_audits_trusted_session(self) -> None:
        self.identities.user_for_identity.return_value = SimpleNamespace(
            id=7,
            status="active",
        )

        self.service.select(
            session_id="session",
            selected_discord_user_id=22,
        )

        self.sessions.select_user.assert_called_once_with(
            session_id="session",
            selected_app_user_id=7,
        )
        event = self.audit.record.call_args
        self.assertEqual(event.args, ("administration.acting_user.selected",))
        self.assertIsNone(event.kwargs["context"].actor_user_id)
        self.assertEqual(event.kwargs["context"].subject_user_id, 22)
        self.assertIn("operator_session", event.kwargs["details"])

    def test_select_rejects_missing_or_disabled_user_and_audits_failure(self) -> None:
        for selected in (None, SimpleNamespace(id=7, status="disabled")):
            with self.subTest(selected=selected):
                self.identities.user_for_identity.return_value = selected
                self.audit.reset_mock()

                with self.assertRaises(AdministrationNotFoundError):
                    self.service.select(
                        session_id="session",
                        selected_discord_user_id=22,
                    )

                event = self.audit.record.call_args
                self.assertEqual(
                    event.args,
                    ("administration.acting_user.select_failed",),
                )
                self.assertEqual(event.kwargs["outcome"], "failed")

    def test_clear_audits_success_and_session_failure(self) -> None:
        self.service.clear(
            session_id="session",
        )
        self.sessions.clear_selection.assert_called_once_with(
            session_id="session",
        )
        self.assertEqual(
            self.audit.record.call_args.args,
            ("administration.acting_user.cleared",),
        )

        self.sessions.clear_selection.side_effect = RuntimeError("store failed")
        with self.assertRaisesRegex(RuntimeError, "store failed"):
            self.service.clear(
                session_id="session",
            )
        event = self.audit.record.call_args
        self.assertEqual(
            event.args,
            ("administration.acting_user.clear_failed",),
        )
        self.assertEqual(event.kwargs["outcome"], "failed")


if __name__ == "__main__":
    unittest.main()
