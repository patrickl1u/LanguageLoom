"""Tests for the guarded legacy-operation-tag cleanup CLI."""

from __future__ import annotations

import io
import unittest
from unittest.mock import MagicMock, patch

from anki_builder_app.administration.legacy_tags import (
    LegacyTagCleanupApplyDisabledError,
    LegacyTagCleanupInspection,
)
from anki_builder_app.tools.remove_legacy_operation_tags import main


class RemoveLegacyOperationTagsToolTests(unittest.TestCase):
    def test_preflight_uses_composed_service_and_closes_container(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.inspect.return_value = _inspection(applied=False)
        container.get.return_value = service

        with (
            patch(
                "anki_builder_app.tools.remove_legacy_operation_tags.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.remove_legacy_operation_tags.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(_arguments("preflight"))

        self.assertEqual(result, 0)
        service.inspect.assert_called_once()
        service.remove.assert_not_called()
        container.close.assert_called_once_with()
        self.assertIn('"tags_removed": 2', output.getvalue())

    def test_remove_reports_disabled_apply_without_a_traceback(self) -> None:
        container = MagicMock()
        service = MagicMock()
        service.remove.side_effect = LegacyTagCleanupApplyDisabledError(
            "legacy operation-tag APPLY is disabled"
        )
        container.get.return_value = service
        with (
            patch(
                "anki_builder_app.tools.remove_legacy_operation_tags.create_app_container",
                return_value=container,
            ),
            patch(
                "anki_builder_app.tools.remove_legacy_operation_tags.load_app_config",
                return_value=object(),
            ),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("sys.stderr", new_callable=io.StringIO) as error_output,
        ):
            result = main(
                _arguments("remove")
                + [
                    "--expected-notes-changed",
                    "2",
                    "--expected-tags-removed",
                    "2",
                    "--confirmation",
                    "REMOVE-LEGACY-OPERATION-TAGS-123456789012345",
                ]
            )

        self.assertEqual(result, 2)
        request = service.remove.call_args.args[0]
        self.assertEqual(request.expected_notes_changed, 2)
        self.assertEqual(request.expected_tags_removed, 2)
        self.assertEqual(
            request.confirmation,
            "REMOVE-LEGACY-OPERATION-TAGS-123456789012345",
        )
        self.assertIn('"operation": "remove"', error_output.getvalue())
        self.assertIn("APPLY is disabled", error_output.getvalue())
        container.close.assert_called_once_with()


def _arguments(operation: str) -> list[str]:
    return [
        operation,
        "--discord-user-id",
        "123456789012345",
        "--expected-profile-name",
        "User 1",
        "--expected-target-id",
        "owned-chinese",
        "--expected-deck-name",
        "Chinese",
    ]


def _inspection(*, applied: bool) -> LegacyTagCleanupInspection:
    return LegacyTagCleanupInspection(
        app_user_id=4,
        account_id="owner-account",
        profile_name="User 1",
        target_id="owned-chinese",
        deck_name="Chinese",
        notes_changed=2,
        tags_removed=2,
        applied=applied,
    )


if __name__ == "__main__":
    unittest.main()
