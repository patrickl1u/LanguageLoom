"""Audit helpers shared by trusted administrator services."""

from __future__ import annotations

from collections.abc import Mapping

from anki_builder_app.observability.audit import AuditContext, AuditEventSink

from .actor import AdministrationActor


def record_administration_failure(
    audit: AuditEventSink,
    event_type: str,
    *,
    operation_id: str,
    actor: AdministrationActor,
    subject_discord_user_id: int | None,
    profile_id: str = "",
    error: Exception,
    details: Mapping[str, object] | None = None,
) -> None:
    """Persist one safe failure event after the owning transaction rolls back."""

    audit.record(
        event_type,
        context=AuditContext(
            operation_id=operation_id,
            profile_id=profile_id,
            actor_user_id=actor.user_id,
            subject_user_id=(
                int(subject_discord_user_id)
                if subject_discord_user_id is not None
                else None
            ),
        ),
        outcome="failed",
        details={
            **actor.audit_details(details),
            "error_type": type(error).__name__,
        },
    )
