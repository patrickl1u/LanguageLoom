"""Immutable Discord server routing projections."""

from __future__ import annotations

from dataclasses import dataclass


AUTO_ADD_ROUTE = "auto_add"
AUTO_TRANSLATE_ROUTE = "auto_translate"
ROUTE_KINDS = frozenset({AUTO_ADD_ROUTE, AUTO_TRANSLATE_ROUTE})


@dataclass(frozen=True, slots=True)
class DiscordServerRouting:
    """Exact channel identifiers authorized for one Discord server."""

    guild_id: int
    auto_add_channel_ids: frozenset[int]
    auto_translate_channel_ids: frozenset[int]
    owner_auto_add_channels: frozenset[tuple[int, int]] = frozenset()

    def allows(self, route_kind: str, channel_id: int, *, user_id: int | None = None) -> bool:
        if route_kind == AUTO_ADD_ROUTE:
            return channel_id in self.auto_add_channel_ids or (
                user_id is not None and (channel_id, user_id) in self.owner_auto_add_channels
            )
        if route_kind == AUTO_TRANSLATE_ROUTE:
            return channel_id in self.auto_translate_channel_ids
        return False
