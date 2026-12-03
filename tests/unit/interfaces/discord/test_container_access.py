"""Tests for Discord container access and request helpers."""

from __future__ import annotations

import unittest

from anki_builder_app.interfaces.discord.container_access import (
    app_container_for_bot,
    request_context_from_interaction,
    request_context_from_message,
)


class FakeInteraction:
    """Small interaction-shaped object for request context tests."""

    def __init__(self) -> None:
        self.user = type("User", (), {"id": "123"})()
        self.guild_id = "456"
        self.channel_id = "789"


class FakeMessage:
    """Small message-shaped object for request context tests."""

    def __init__(self) -> None:
        self.author = type("Author", (), {"id": "234"})()
        self.guild = type("Guild", (), {"id": "567"})()
        self.channel = type("Channel", (), {"id": "890"})()


class DiscordContainerAccessTests(unittest.TestCase):
    """Verify Discord request helpers produce request-scoped context."""

    def test_request_context_from_interaction_extracts_ids(self) -> None:
        context = request_context_from_interaction(FakeInteraction(), profile_id="profile-a")

        self.assertEqual(context.user_id, 123)
        self.assertEqual(context.guild_id, 456)
        self.assertEqual(context.channel_id, 789)
        self.assertEqual(context.profile_id, "profile-a")

    def test_request_context_from_message_extracts_ids(self) -> None:
        context = request_context_from_message(FakeMessage(), profile_id="profile-b")

        self.assertEqual(context.user_id, 234)
        self.assertEqual(context.guild_id, 567)
        self.assertEqual(context.channel_id, 890)
        self.assertEqual(context.profile_id, "profile-b")

    def test_app_container_for_bot_uses_bot_owned_container(self) -> None:
        bot = type("Bot", (), {})()
        owned = object()

        bot.service_container = owned
        self.assertIs(app_container_for_bot(bot), owned)

    def test_app_container_for_bot_requires_container(self) -> None:
        bot = type("Bot", (), {})()

        with self.assertRaisesRegex(RuntimeError, "require an injected app container"):
            app_container_for_bot(bot)


if __name__ == "__main__":
    unittest.main()
