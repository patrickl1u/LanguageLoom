"""Permission-aware Discord server routing application service."""

from __future__ import annotations

from dataclasses import dataclass

from .models import DiscordServerRouting
from .ports import DiscordServerRoutingRepository


@dataclass(frozen=True, slots=True)
class DiscordServerRoutingService:
    repository: DiscordServerRoutingRepository

    def status(self, *, guild_id: int) -> DiscordServerRouting:
        return self.repository.routing_for_guild(guild_id)

    def configure(
        self,
        *,
        guild_id: int,
        route_kind: str,
        channel_id: int,
        enabled: bool,
        actor_discord_user_id: int,
        actor_can_manage_guild: bool,
    ) -> DiscordServerRouting:
        if not actor_can_manage_guild:
            raise PermissionError(
                "Manage Server permission is required to configure automatic channels."
            )
        return self.repository.configure_route(
            guild_id=guild_id,
            route_kind=route_kind,
            channel_id=channel_id,
            enabled=enabled,
            configured_by_discord_user_id=actor_discord_user_id,
        )
