"""Protocol for Discord message handlers."""

from __future__ import annotations

from typing import Protocol

import discord


class DiscordMessageHandler(Protocol):
    """Interface for message handlers owned by the merged bot."""

    async def can_handle(self, message: discord.Message) -> bool:
        """Return whether this handler should process the message."""

    async def handle(self, message: discord.Message) -> bool:
        """Handle the message and return whether processing is complete."""
