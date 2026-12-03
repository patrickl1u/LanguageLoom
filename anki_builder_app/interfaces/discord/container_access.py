"""Helpers for using the app container from Discord command handlers."""

from __future__ import annotations

from types import TracebackType
from typing import Any, Protocol

from anki_builder_app.composition.context import DiscordRequestContext

_CONTAINER_ATTR = "service_container"


class DiscordRequestContainer(Protocol):
    """Request-scoped dependency container used by Discord callbacks."""

    def __enter__(self) -> DiscordRequestContainer:
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        ...

    def get(self, dependency: object) -> Any:
        ...


class DiscordAppContainer(Protocol):
    """Application-scoped container capable of opening Discord request scopes."""

    def __call__(self, context: dict[type, object]) -> DiscordRequestContainer:
        ...

    def get(self, dependency: object) -> Any:
        ...

    def close(self) -> None:
        ...


def app_container_for_bot(bot: Any) -> DiscordAppContainer:
    """Return the bot-owned app container."""

    existing = getattr(bot, _CONTAINER_ATTR, None)
    if existing is not None:
        return existing
    raise RuntimeError("Discord command callbacks require an injected app container")


def request_context_from_interaction(
    interaction: Any,
    profile_id: str | None = None,
) -> DiscordRequestContext:
    """Build a request context from a Discord interaction-like object."""

    user = getattr(interaction, "user", None)
    user_id = getattr(user, "id", None)
    guild_id = getattr(interaction, "guild_id", None)
    if guild_id is None:
        guild = getattr(interaction, "guild", None)
        guild_id = getattr(guild, "id", None)
    channel_id = getattr(interaction, "channel_id", None)
    if channel_id is None:
        channel = getattr(interaction, "channel", None)
        channel_id = getattr(channel, "id", None)
    return DiscordRequestContext(
        user_id=_optional_int(user_id),
        guild_id=_optional_int(guild_id),
        channel_id=_optional_int(channel_id),
        profile_id=profile_id,
        request_id=str(getattr(interaction, "id", "") or "") or None,
        operation_name="discord_interaction",
    )


def request_context_from_message(
    message: Any,
    profile_id: str | None = None,
) -> DiscordRequestContext:
    """Build a request context from a Discord message-like object."""

    author = getattr(message, "author", None)
    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    return DiscordRequestContext(
        user_id=_optional_int(getattr(author, "id", None)),
        guild_id=_optional_int(getattr(guild, "id", None)),
        channel_id=_optional_int(getattr(channel, "id", None)),
        profile_id=profile_id,
        request_id=str(getattr(message, "id", "") or "") or None,
        operation_name="discord_message",
    )


def interaction_matches_owner_scope(
    interaction: Any,
    *,
    user_id: int,
    guild_id: int | None,
) -> bool:
    """Match a callback to the exact user and guild that created its session."""

    interaction_user_id = getattr(
        getattr(interaction, "user", None), "id", None,
    )
    interaction_guild_id = getattr(interaction, "guild_id", None)
    if interaction_guild_id is None:
        interaction_guild_id = getattr(
            getattr(interaction, "guild", None), "id", None,
        )
    return interaction_user_id == user_id and interaction_guild_id == guild_id


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        return None
    try:
        return int(value)
    except ValueError:
        return None
