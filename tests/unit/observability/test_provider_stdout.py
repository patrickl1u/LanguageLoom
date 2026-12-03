"""Tests for structured provider stdout events."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from anki_builder_app.observability.provider_events import ProviderEventContext
from anki_builder_app.observability.provider_stdout import (
    JsonStdoutProviderEventSink,
)


class ProviderStdoutTests(unittest.TestCase):
    """Verify provider events are machine-readable and profile-scoped."""

    def test_json_stdout_provider_event_sink_emits_profile_context(self) -> None:
        stream = io.StringIO()
        sink = JsonStdoutProviderEventSink()

        with redirect_stdout(stream):
            sink.record(
                "provider.example.completed",
                context=ProviderEventContext(
                    profile_id="profile-a",
                    language_pack_id="language-a",
                    card_template_id="template-a",
                    provider_id="provider-a",
                    user_id=123,
                    guild_id=456,
                    channel_id=789,
                ),
                details={"elapsed_ms": 5, "path": Path("cache/item.json")},
            )

        event = json.loads(stream.getvalue())

        self.assertEqual(event["event_type"], "provider.example.completed")
        self.assertEqual(event["profile_id"], "profile-a")
        self.assertEqual(event["language_pack_id"], "language-a")
        self.assertEqual(event["card_template_id"], "template-a")
        self.assertEqual(event["provider_id"], "provider-a")
        self.assertEqual(event["user_id"], 123)
        self.assertEqual(event["guild_id"], 456)
        self.assertEqual(event["channel_id"], 789)
        self.assertEqual(event["details"]["elapsed_ms"], 5)
        self.assertEqual(event["details"]["path"], "cache/item.json")
        self.assertIn("timestamp", event)


if __name__ == "__main__":
    unittest.main()
