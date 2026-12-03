"""Auto-open the edit UI from plain words in the edit channel."""

from __future__ import annotations

import re

import discord

from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.commands.edit import handle_edit_message

_HAN_RE = re.compile(r"[\u3400-\u9fff]")


class EditWordMessageHandler:
    """Handle plain word messages as /edit requests in the edit-only channel."""

    def __init__(self, container: DiscordAppContainer, edit_channel_id: int | None) -> None:
        self._container = container
        self._edit_channel_id = edit_channel_id

    async def can_handle(self, message: discord.Message) -> bool:
        """Return whether the message should open the editor."""
        content = (message.content or "").strip()
        return (
            not message.author.bot
            and self._edit_channel_id is not None
            and message.channel.id == self._edit_channel_id
            and _looks_like_edit_word(content)
        )

    async def handle(self, message: discord.Message) -> bool:
        """Open the edit UI for the message content."""
        await handle_edit_message(message, message.content.strip(), container=self._container)
        return True


def _looks_like_edit_word(content: str) -> bool:
    if not content:
        return False
    if content.startswith(("http://", "https://", "!", "/", "~")):
        return False
    if "\n" in content or "," in content:
        return False
    if len(content) > 20:
        return False
    return bool(_HAN_RE.search(content))
