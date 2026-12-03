"""discord.py adapter for library-neutral presentation payloads."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

import discord

from .chinese import ChineseDisplayFormatter
from .budget import fit_discord_payload
from .models import DiscordEmbedSpec, DiscordMessagePayload


DiscordSend = Callable[..., Awaitable[Any]]


@runtime_checkable
class PresentingDiscordView(Protocol):
    """Optional view-owned projection of its matching message payload."""

    def presentation_payload(self, payload: DiscordMessagePayload) -> DiscordMessagePayload: ...


@runtime_checkable
class DeferredDiscordView(Protocol):
    """Explicit lifecycle for optional content loaded after message delivery."""

    def after_delivery(
        self, edit: DiscordSend, payload: DiscordMessagePayload
    ) -> None: ...


@runtime_checkable
class EditableDiscordMessage(Protocol):
    async def edit(self, **kwargs: Any) -> Any: ...


def _delivered(view: Any, message: Any, payload: DiscordMessagePayload) -> None:
    if not isinstance(view, DeferredDiscordView):
        return
    if isinstance(message, discord.InteractionCallbackResponse):
        message = message.resource
    if isinstance(message, EditableDiscordMessage):
        view.after_delivery(message.edit, payload)


async def send_discord_payload(
    send: DiscordSend,
    payload: DiscordMessagePayload,
    *,
    display: ChineseDisplayFormatter | None = None,
    view: Any | None = None,
    files: list[discord.File] | None = None,
    ephemeral: bool | None = None,
) -> Any:
    """Send a presentation payload through a discord.py send-compatible callable."""

    if isinstance(view, PresentingDiscordView):
        payload = view.presentation_payload(payload)
    fitted = fit_discord_payload(display.payload(payload) if display is not None else payload)
    kwargs: dict[str, Any] = {}
    if fitted.embeds:
        kwargs["embeds"] = [_to_discord_embed(embed) for embed in fitted.embeds]
    if view is not None:
        kwargs["view"] = view
    if files:
        kwargs["files"] = files
    if ephemeral is not None:
        kwargs["ephemeral"] = ephemeral
    message = await send(fitted.content, **kwargs)
    _delivered(view, message, payload)
    return message


async def edit_discord_payload(
    edit_message: Callable[..., Awaitable[Any]],
    payload: DiscordMessagePayload,
    *,
    display: ChineseDisplayFormatter | None = None,
    view: Any | None = None,
    replace_embeds: bool = False,
) -> Any:
    """Edit a payload; optionally clear old embeds when the new payload has none."""

    if isinstance(view, PresentingDiscordView):
        payload = view.presentation_payload(payload)
    fitted = fit_discord_payload(display.payload(payload) if display is not None else payload)
    kwargs: dict[str, Any] = {
        "content": fitted.content,
    }
    if fitted.embeds or replace_embeds:
        kwargs["embeds"] = [_to_discord_embed(embed) for embed in fitted.embeds]
    if view is not None:
        kwargs["view"] = view
    message = await edit_message(**kwargs)
    _delivered(view, message, payload)
    return message


def _to_discord_embed(spec: DiscordEmbedSpec) -> discord.Embed:
    embed = discord.Embed(
        title=spec.title or None,
        description=spec.description or None,
        color=discord.Color(spec.color) if spec.color is not None else None,
    )
    for field in spec.fields:
        embed.add_field(
            name=field.name or "\u200b",
            value=field.value or "\u200b",
            inline=field.inline,
        )
    if spec.footer:
        embed.set_footer(text=spec.footer)
    return embed
