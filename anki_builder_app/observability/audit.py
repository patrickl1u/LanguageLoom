"""Contracts and models for durable application audit events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping, Protocol


AuditOutcome = Literal["succeeded", "failed"]


@dataclass(frozen=True, slots=True)
class AuditContext:
    """Identity and request metadata attached to one audit event."""

    operation_id: str
    profile_id: str = ""
    actor_user_id: int | None = None
    subject_user_id: int | None = None
    guild_id: int | None = None
    channel_id: int | None = None


class AuditEventSink(Protocol):
    """Sink for structured audit events."""

    def record(
        self,
        event_type: str,
        *,
        context: AuditContext,
        outcome: AuditOutcome = "succeeded",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Persist one audit event."""
