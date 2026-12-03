"""Structural view ports for background publication without controller cycles."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

import discord

from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.deck_content.workflows.selective_add_models import SelectiveAddPreview
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer
from anki_builder_app.interfaces.discord.edit_sessions.models import EditSessionId
from anki_builder_app.interfaces.discord.edit_sessions.selective_add import SelectiveAddSessionService
from anki_builder_app.interfaces.discord.presentation import DiscordMessagePayload


class CardStatusPort(Protocol):
    async def quiesce(self) -> None: ...


class SoundSuggestionsPort(Protocol):
    menu: discord.ui.Select | None
    view: SelectivePreviewView

    def stop(self) -> None: ...
    def decorate_payload(self, payload: DiscordMessagePayload) -> DiscordMessagePayload: ...


class SelectivePreviewView(Protocol):
    container: DiscordAppContainer
    context: DiscordRequestContext
    source_selection_revision: int
    source_review_revision: int
    publication_lock: asyncio.Lock
    sound_suggestions: SoundSuggestionsPort | None
    status_view_factory: Callable[[], SelectivePreviewView]

    @property
    def card_status(self) -> CardStatusPort: ...
    @property
    def preview(self) -> SelectiveAddPreview: ...
    @property
    def session_id(self) -> EditSessionId: ...
    @property
    def sessions(self) -> SelectiveAddSessionService: ...
    def current_payload(self) -> DiscordMessagePayload: ...
    def is_finished(self) -> bool: ...
    def stop(self) -> None: ...
    def add_item(self, item: discord.ui.Item[Any]) -> Any: ...
    def remove_item(self, item: discord.ui.Item[Any]) -> Any: ...
