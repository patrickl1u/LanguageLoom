"""Tests for trusted study-target administration."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from anki_builder_app.administration.actor import AdministrationActor
from anki_builder_app.administration.errors import (
    AdministrationConflictError,
    AdministrationForbiddenError,
    AdministrationNotFoundError,
)
from anki_builder_app.administration.targets import TargetAdministrationService


class TargetAdministrationServiceTests(unittest.TestCase):
    def test_delegates_to_lifecycle_and_translates_domain_errors(self) -> None:
        lifecycle = MagicMock()
        expected = lifecycle.delete_target_as_admin.return_value
        service = TargetAdministrationService(lifecycle)

        result = service.delete(
            actor=AdministrationActor.trusted_web_session("admin-session"),
            subject_discord_user_id=22,
            target_id="target",
        )

        self.assertIs(result, expected)
        lifecycle.delete_target_as_admin.assert_called_once_with(
            administrator_discord_user_id=None,
            operator_session=AdministrationActor.trusted_web_session(
                "admin-session"
            ).session_fingerprint,
            owner_discord_user_id=22,
            target_id="target",
        )

        cases = (
            (LookupError("missing"), AdministrationNotFoundError),
            (PermissionError("protected"), AdministrationForbiddenError),
            (ValueError("conflict"), AdministrationConflictError),
        )
        for raised, expected_error in cases:
            with self.subTest(raised=type(raised).__name__):
                lifecycle.delete_target_as_admin.side_effect = raised
                with self.assertRaisesRegex(expected_error, str(raised)):
                    service.delete(
                        actor=AdministrationActor.trusted_web_session(
                            "admin-session"
                        ),
                        subject_discord_user_id=22,
                        target_id="target",
                    )


if __name__ == "__main__":
    unittest.main()
