"""Application-owned updates to the original card synchronization receipt."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
import logging
from time import monotonic
from typing import Any, Protocol, runtime_checkable

import discord

from anki_builder_app.deck_content.mutation_results import MutationResult
from anki_builder_app.interfaces.sync_status import render_mutation_sync, sync_status_text
from anki_builder_app.interfaces.discord.presentation import (
    DiscordMessagePayload, DiscordSend, edit_discord_payload, send_discord_payload,
)
from anki_builder_app.interfaces.discord.presentation.chinese import ChineseDisplayFormatter
from anki_builder_app.user_sync.status import UserSyncStatus, UserSyncStatusService
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.interfaces.discord.container_access import DiscordAppContainer

LOGGER = logging.getLogger(__name__)


async def send_mutation_payload(
    send: DiscordSend, payload: DiscordMessagePayload, *,
    container: DiscordAppContainer, context: DiscordRequestContext,
    mutation: MutationResult, **kwargs: Any,
) -> Any:
    """Watch only results carrying a durable synchronization receipt."""
    if not mutation.sync.sync_job_id:
        return await send_discord_payload(send, payload, **kwargs)
    return await container.get(DiscordSyncFeedback).send(
        send, payload, user_id=context.user_id, mutation=mutation, **kwargs
    )


async def edit_mutation_payload(
    edit: DiscordSend, payload: DiscordMessagePayload, *,
    container: DiscordAppContainer, context: DiscordRequestContext,
    mutation: MutationResult, **kwargs: Any,
) -> Any:
    if not mutation.sync.sync_job_id:
        return await edit_discord_payload(edit, payload, **kwargs)
    return await container.get(DiscordSyncFeedback).edit(
        edit, payload, user_id=context.user_id, mutation=mutation, **kwargs
    )


@runtime_checkable
class SyncReceiptMessage(Protocol):
    id: int
    content: str
    embeds: list[discord.Embed]

    async def edit(self, **kwargs: Any) -> Any: ...
    async def fetch(self) -> Any: ...


class DiscordSyncFeedback:
    """Track persisted work for ten minutes; restarts fall back to /anki_status."""

    def __init__(
        self, statuses: UserSyncStatusService, *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.statuses = statuses
        self.sleep = sleep
        self.clock = clock
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._closed = False

    async def send(
        self, send: DiscordSend, payload: DiscordMessagePayload, *,
        user_id: int | None, mutation: MutationResult, **kwargs: Any,
    ) -> Any:
        return await self._deliver(send_discord_payload, send, payload, user_id, mutation, kwargs)

    async def edit(
        self, edit: DiscordSend, payload: DiscordMessagePayload, *,
        user_id: int | None, mutation: MutationResult, **kwargs: Any,
    ) -> Any:
        return await self._deliver(edit_discord_payload, edit, payload, user_id, mutation, kwargs)

    async def _deliver(
        self, deliver: Callable[..., Awaitable[Any]], send: DiscordSend,
        payload: DiscordMessagePayload, user_id: int | None,
        mutation: MutationResult, kwargs: dict[str, Any],
    ) -> Any:
        status = await self._read(user_id, mutation.identity.operation_id)
        text = render_mutation_sync(mutation)
        if status is not None:
            updated = sync_status_text(status)
            payload = _replace_status(payload, text, updated)
            text = updated
        message = await deliver(send, payload, **kwargs)
        if isinstance(message, discord.InteractionCallbackResponse):
            message = message.resource
        if (not self._closed and status is not None and status.pending
                and isinstance(message, SyncReceiptMessage)):
            await self.cancel_message(message.id)
            task = asyncio.create_task(self._watch(
                message, payload, text, user_id, mutation.identity.operation_id,
                kwargs.get("display"),
            ), name="anki-sync-receipt")
            self._tasks[message.id] = task
            task.add_done_callback(lambda done: self._finished(message.id, done))
        return message

    async def _read(self, user_id: int | None, mutation_id: str) -> UserSyncStatus | None:
        if user_id is None:
            return None
        try:
            return await asyncio.to_thread(
                self.statuses.for_discord_user, user_id, mutation_id=mutation_id
            )
        except Exception as error:
            LOGGER.warning("Sync status read unavailable (%s)", type(error).__name__)
            return None

    async def _watch(
        self, message: SyncReceiptMessage, payload: DiscordMessagePayload,
        text: str, user_id: int | None, mutation_id: str,
        display: ChineseDisplayFormatter | None,
    ) -> None:
        deadline = self.clock() + 600
        expected = _fingerprint(message)
        try:
            while self.clock() < deadline:
                await self.sleep(5)
                status = await self._read(user_id, mutation_id)
                if status is None:
                    return
                updated = sync_status_text(status)
                # Stop if another action replaced this receipt. View-only edits
                # (such as expired Undo controls) remain intact.
                current = await message.fetch()
                if _fingerprint(current) != expected:
                    return
                if updated != text:
                    payload = _replace_status(payload, text, updated)
                    message = await edit_discord_payload(current.edit, payload, display=display)
                    expected = _fingerprint(message)
                    text = updated
                if not status.pending:
                    return
        except Exception as error:
            LOGGER.info("Sync receipt updates stopped (%s)", type(error).__name__)

    def _finished(self, message_id: int, task: asyncio.Task[None]) -> None:
        if self._tasks.get(message_id) is task:
            self._tasks.pop(message_id)

    async def cancel_message(self, message_id: int) -> None:
        task = self._tasks.pop(message_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def aclose(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()


def _fingerprint(message: SyncReceiptMessage) -> tuple:
    return message.content, [embed.to_dict() for embed in message.embeds]


def _replace_status(payload: DiscordMessagePayload, previous: str, current: str) -> DiscordMessagePayload:
    return replace(
        payload, content=payload.content.replace(previous, current),
        embeds=tuple(replace(embed, fields=tuple(
            replace(field, value=current) if field.name == "Sync Status" else field
            for field in embed.fields
        )) for embed in payload.embeds),
    )
