"""Serialize edits to one delivered, revisioned preview message."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from anki_builder_app.interfaces.discord.presentation.adapter import (
    EditableDiscordMessage,
)


class PreviewMessage:
    """A message owner shared by a preview and its replacement modal views."""

    def __init__(self, message: EditableDiscordMessage, revision: int) -> None:
        self.message = message
        self._revision = revision
        self._closed = False
        self._lock = asyncio.Lock()

    def advance(self, revision: int) -> None:
        """Reserve a replacement before yielding to Discord delivery."""
        if revision < self._revision:
            raise ValueError("Cannot render an older preview")
        self._revision = revision
        self._closed = False

    async def edit(self, revision: int, **payload: Any) -> bool:
        async with self._lock:
            if revision != self._revision or self._closed:
                return False
            await self.message.edit(**payload)
            return True

    async def send_replacement(
        self,
        revision: int,
        send: Callable[..., Awaitable[Any]],
        content: str,
        **payload: Any,
    ) -> bool:
        """Track fallback delivery so expiry and discard reach the visible view."""
        async with self._lock:
            if revision != self._revision or self._closed:
                return False
            self.message = await send(content, wait=True, **payload)
            return True

    async def retire(self, revision: int, content: str) -> None:
        async with self._lock:
            if revision != self._revision or self._closed:
                return
            self._closed = True
            try:
                await self.message.edit(content=content, view=None)
            except discord.HTTPException:
                # Deleted/uneditable messages need no replacement channel reply.
                pass
