"""Tests for plain-message edit channel routing."""

from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from anki_builder_app.interfaces.discord.messages.edit_word import (
    EditWordMessageHandler,
    _looks_like_edit_word,
)


class EditWordMessageHandlerTests(unittest.TestCase):
    """Verify plain messages are conservatively recognized as edit requests."""

    def test_plain_hanzi_word_is_edit_request(self) -> None:
        self.assertTrue(_looks_like_edit_word("\u52d9\u5be6"))

    def test_commands_and_lists_are_ignored(self) -> None:
        self.assertFalse(_looks_like_edit_word("/edit \u52d9\u5be6"))
        self.assertFalse(_looks_like_edit_word("\u52d9\u5be6, \u5be6\u969b"))
        self.assertFalse(_looks_like_edit_word("\u52d9\u5be6\n\u5be6\u969b"))


class EditWordMessageHandleTests(unittest.IsolatedAsyncioTestCase):
    async def test_handle_passes_container_to_edit_response(self) -> None:
        container = object()
        handler = EditWordMessageHandler(container=container, edit_channel_id=123)
        message = type("Message", (), {"content": " \u52d9\u5be6 "})()

        with patch(
            "anki_builder_app.interfaces.discord.messages.edit_word.handle_edit_message",
            new_callable=AsyncMock,
        ) as handle_edit_message:
            handled = await handler.handle(message)

        self.assertTrue(handled)
        handle_edit_message.assert_awaited_once_with(
            message,
            "\u52d9\u5be6",
            container=container,
        )

    async def test_can_handle_requires_configured_matching_channel(self) -> None:
        message = SimpleNamespace(
            content="\u52d9\u5be6",
            author=SimpleNamespace(bot=False),
            channel=SimpleNamespace(id=123),
        )

        self.assertTrue(
            await EditWordMessageHandler(
                container=object(),
                edit_channel_id=123,
            ).can_handle(message)
        )
        self.assertFalse(
            await EditWordMessageHandler(
                container=object(),
                edit_channel_id=None,
            ).can_handle(message)
        )


if __name__ == "__main__":
    unittest.main()
