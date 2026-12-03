"""Tests for the guarded study-target clone operator CLI."""

from __future__ import annotations

from dataclasses import dataclass
import io
import unittest
from unittest.mock import MagicMock, patch

from anki_builder_app.tools.clone_study_target import main


@dataclass(frozen=True)
class _Result:
    operation: str
    note_count: int


class CloneStudyTargetToolTests(unittest.TestCase):
    def test_every_operation_uses_the_composed_service_and_closes_container(self) -> None:
        for operation in ("preflight", "apply", "status", "cleanup"):
            with self.subTest(operation=operation):
                container = MagicMock()
                service = MagicMock()
                getattr(service, operation).return_value = _Result(operation, 11_889)
                container.get.return_value = service

                with (
                    patch(
                        "anki_builder_app.tools.clone_study_target.create_app_container",
                        return_value=container,
                    ),
                    patch(
                        "anki_builder_app.tools.clone_study_target.load_app_config",
                        return_value=object(),
                    ),
                    patch("sys.stdout", new_callable=io.StringIO) as output,
                ):
                    result = main(_arguments(operation))

                self.assertEqual(result, 0)
                getattr(service, operation).assert_called_once()
                request = getattr(service, operation).call_args.args[0]
                self.assertEqual(request.source_discord_user_id, 111111111111111111)
                self.assertEqual(
                    request.destination_discord_user_id,
                    120000000000000005,
                )
                self.assertEqual(request.expected_source_note_count, 11_889)
                self.assertEqual(request.expected_source_media_count, 16_684)
                self.assertEqual(request.expected_content_fingerprint, "a" * 64)
                self.assertEqual(request.expected_clone_note_count, 11_889)
                self.assertEqual(request.expected_clone_card_count, 11_889)
                self.assertEqual(request.confirmation, "confirmation")
                self.assertIn(f'"operation": "{operation}"', output.getvalue())
                container.close.assert_called_once_with()


def _arguments(operation: str) -> list[str]:
    return [
        operation,
        "--source-discord-user-id",
        "111111111111111111",
        "--destination-discord-user-id",
        "120000000000000005",
        "--expected-source-profile-name",
        "User 1",
        "--expected-source-target-id",
        "default-chinese",
        "--expected-source-deck-name",
        "Chinese",
        "--expected-source-model-name",
        "Chinese JSON Vocab+++",
        "--expected-source-note-count",
        "11889",
        "--expected-source-card-count",
        "11889",
        "--expected-destination-profile-name",
        "AnkiBuilderUser-120000000000000005",
        "--expected-destination-current-target-id",
        "onboard-120000000000000005-chinese",
        "--destination-target-id",
        "canary-120000000000000005-chinese-111111111111111111",
        "--destination-display-name",
        "Chinese Sync Canary (257 Clone)",
        "--destination-deck-name",
        "AnkiBuilder Canary 111111111111111111::Chinese",
        "--expected-destination-model-name",
        "Chinese JSON Vocab+++",
        "--expected-source-media-count",
        "16684",
        "--expected-content-fingerprint",
        "a" * 64,
        "--expected-clone-note-count",
        "11889",
        "--expected-clone-card-count",
        "11889",
        "--confirmation",
        "confirmation",
    ]


if __name__ == "__main__":
    unittest.main()
