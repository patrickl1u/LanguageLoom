"""Tests for Discord runtime identity and readiness publication."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest

from anki_builder_app.interfaces.discord.runtime_status import (
    MAX_DISCORD_ACTIVITY_NAME_LENGTH,
    DiscordReadinessMarker,
    DiscordRuntimeStatus,
)


class DiscordRuntimeStatusTests(unittest.TestCase):
    def test_activity_identifies_environment_revision_and_readiness(self) -> None:
        status = DiscordRuntimeStatus(
            environment_name="staging",
            release_revision="b440b805e7a7bb37d60d",
        )

        self.assertEqual(status.short_revision, "b440b805e7a7")
        self.assertEqual(
            status.activity_name,
            "staging | b440b805e7a7 | ready",
        )

    def test_activity_is_bounded_for_discord(self) -> None:
        status = DiscordRuntimeStatus(
            environment_name="x" * 200,
            release_revision="revision",
        )

        self.assertEqual(
            len(status.activity_name),
            MAX_DISCORD_ACTIVITY_NAME_LENGTH,
        )

    def test_activity_omits_non_deployment_revision_placeholder(
        self,
    ) -> None:
        status = DiscordRuntimeStatus(
            environment_name="staging",
            release_revision="development",
        )

        self.assertFalse(status.has_release_revision)
        self.assertEqual(status.activity_name, "staging | ready")

    def test_marker_atomically_publishes_and_clears_runtime_identity(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            marker_path = Path(temp_dir) / "status" / "bot-ready"
            marker = DiscordReadinessMarker(marker_path)
            status = DiscordRuntimeStatus(
                environment_name="staging",
                release_revision="abcdef1234567890",
            )

            marker.mark_ready(status)
            payload = json.loads(marker_path.read_text(encoding="utf-8"))

            self.assertEqual(payload["environment"], "staging")
            self.assertEqual(
                payload["release_revision"],
                "abcdef1234567890",
            )
            self.assertTrue(payload["ready_at"].endswith("+00:00"))
            self.assertEqual(list(marker_path.parent.glob("*.tmp")), [])
            marker.require_ready(status)

            marker.clear()
            self.assertFalse(marker_path.exists())
            marker.clear()

    def test_marker_rejects_a_different_environment_or_full_revision(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            marker = DiscordReadinessMarker(Path(temp_dir) / "bot-ready")
            expected = DiscordRuntimeStatus("prod", "a" * 40)
            for observed in (
                DiscordRuntimeStatus("staging", expected.release_revision),
                DiscordRuntimeStatus("prod", "a" * 12 + "b" * 28),
            ):
                with self.subTest(observed=observed):
                    marker.mark_ready(observed)
                    with self.assertRaisesRegex(
                        ValueError, "not ready for this runtime"
                    ):
                        marker.require_ready(expected)

    def test_invalid_markers_fail_without_disclosing_contents(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "bot-ready"
            marker = DiscordReadinessMarker(path)
            expected = DiscordRuntimeStatus("prod", "a" * 40)
            for raw in (
                b"",
                b"private-invalid-content",
                b"x" * 4097,
                b"[]",
                json.dumps(
                    {
                        "environment": "prod",
                        "release_revision": "a" * 40,
                        "ready_at": "2026-09-05T10:00:00",
                    }
                ).encode(),
            ):
                with self.subTest(size=len(raw)):
                    path.write_bytes(raw)
                    with self.assertRaises(ValueError) as raised:
                        marker.require_ready(expected)
                    self.assertEqual(
                        str(raised.exception),
                        "Discord readiness marker is not ready for this runtime",
                    )
            path.unlink()
            with self.assertRaises(ValueError):
                marker.require_ready(expected)
            target = Path(temp_dir) / "target"
            DiscordReadinessMarker(target).mark_ready(expected)
            path.symlink_to(target)
            with self.assertRaises(ValueError):
                marker.require_ready(expected)
            path.unlink()
            os.mkfifo(path)
            with self.assertRaises(ValueError):
                marker.require_ready(expected)


if __name__ == "__main__":
    unittest.main()
