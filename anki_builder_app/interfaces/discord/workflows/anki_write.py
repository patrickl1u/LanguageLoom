"""Discord ownership and waiting feedback for a single Anki write callback."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
import logging
from typing import Concatenate, ParamSpec, TypeVar

import discord

from anki_builder_app.anki_runtime.admission import AnkiAdmissionProgress
from anki_builder_app.interfaces.discord.presentation import DiscordSend


LOGGER = logging.getLogger(__name__)
_Owner = TypeVar("_Owner")
_Result = TypeVar("_Result")
_Parameters = ParamSpec("_Parameters")
ANKI_WAITING_MESSAGE = (
    "Waiting for Anki access. This request will continue automatically "
    "(up to five minutes of waiting); "
    "please do not submit it again."
)


async def complete_write(awaitable: Awaitable[_Result]) -> _Result:
    """Keep callback-owned claims until its thread and finalization have finished.

    Cancelling an asyncio waiter cannot stop its worker thread. Shield the whole
    callback, including its existing success/recovery handling, and propagate the
    cancellation only after that handler has settled ownership. No task is left
    behind for a later callback to race.
    """

    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


def owned_write_callback(
    callback: Callable[
        Concatenate[_Owner, discord.Interaction, _Parameters], Awaitable[_Result]
    ],
) -> Callable[Concatenate[_Owner, discord.Interaction, _Parameters], Awaitable[_Result]]:
    """Protect a view's entire revision-bound write callback from cancellation."""

    @wraps(callback)
    async def protected(
        owner: _Owner,
        interaction: discord.Interaction,
        /,
        *args: _Parameters.args,
        **kwargs: _Parameters.kwargs,
    ) -> _Result:
        return await complete_write(callback(owner, interaction, *args, **kwargs))

    return protected


def owned_interaction_write(
    callback: Callable[Concatenate[discord.Interaction, _Parameters], Awaitable[_Result]],
) -> Callable[Concatenate[discord.Interaction, _Parameters], Awaitable[_Result]]:
    """Keep a command's completion handling alive when its caller disconnects."""

    @wraps(callback)
    async def protected(
        interaction: discord.Interaction,
        /,
        *args: _Parameters.args,
        **kwargs: _Parameters.kwargs,
    ) -> _Result:
        return await complete_write(callback(interaction, *args, **kwargs))

    return protected


def admission_feedback(send: DiscordSend) -> Callable[[AnkiAdmissionProgress], None]:
    """Marshal one neutral wait notice from a worker thread onto Discord's loop."""

    loop = asyncio.get_running_loop()
    sent = False
    state = "acquired"
    pending: set[asyncio.Task[None]] = set()

    async def deliver() -> None:
        try:
            await send(ANKI_WAITING_MESSAGE)
        except Exception as error:
            LOGGER.warning(
                "Anki wait feedback unavailable failure_type=%s", type(error).__name__
            )

    def schedule() -> None:
        nonlocal sent
        if sent or state != "waiting":
            return
        sent = True
        task = loop.create_task(deliver())
        pending.add(task)
        task.add_done_callback(pending.discard)

    def progress(value: AnkiAdmissionProgress) -> None:
        nonlocal state
        state = value.state
        # Admission reports its initial state before attempting the gateway;
        # that alone is not evidence of contention and must not show a warning.
        if state == "waiting" and value.waited_seconds >= 1.0 and not loop.is_closed():
            loop.call_soon_threadsafe(schedule)

    return progress
