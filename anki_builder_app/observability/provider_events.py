"""Contracts and timing helpers for structured provider events."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping, Protocol


@dataclass(frozen=True)
class ProviderEventContext:
    """Profile and provider identity attached to provider events."""

    profile_id: str
    language_pack_id: str
    card_template_id: str
    provider_id: str
    user_id: int | None = None
    guild_id: int | None = None
    channel_id: int | None = None


class ProviderEventSink(Protocol):
    """Sink for structured provider timing and routing events."""

    def record(
        self,
        event_type: str,
        *,
        context: ProviderEventContext,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Record one provider event."""


def elapsed_ms(started_at: float) -> int:
    """Return whole milliseconds elapsed since a perf-counter timestamp."""

    return int((time.perf_counter() - started_at) * 1000)
