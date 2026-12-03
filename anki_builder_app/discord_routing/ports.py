"""Application-facing Discord server routing persistence contract."""

from __future__ import annotations

from typing import Protocol

from .models import DiscordServerRouting


class DiscordServerRoutingRepository(Protocol):
    def routing_for_guild(self, guild_id: int) -> DiscordServerRouting: ...

    def pending_legacy_channel_ids(self) -> frozenset[int]: ...

    def resolve_legacy_channel(self, *, channel_id: int, guild_id: int) -> None: ...

    def configure_route(
        self,
        *,
        guild_id: int,
        route_kind: str,
        channel_id: int,
        enabled: bool,
        configured_by_discord_user_id: int,
    ) -> DiscordServerRouting: ...

    def migrate_legacy_routes(
        self,
        *,
        guild_id: int,
        auto_add_channel_ids: frozenset[int],
        auto_translate_channel_ids: frozenset[int],
    ) -> bool: ...
