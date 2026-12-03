"""Trusted Tailnet administration acting-user selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.users.ports import UserIdentityRepository

from .actor import AdministrationActor
from .audit import record_administration_failure
from .errors import AdministrationNotFoundError


class OperatorSessionStore(Protocol):
    """Server-side acting-user state required by administration."""

    def select_user(
        self,
        *,
        session_id: str,
        selected_app_user_id: int,
    ) -> object: ...

    def clear_selection(
        self,
        *,
        session_id: str,
    ) -> object: ...


@dataclass(frozen=True, slots=True)
class ActingUserAdministrationService:
    """Select or clear effective users without changing administrator identity."""

    identities: UserIdentityRepository
    sessions: OperatorSessionStore
    audit: AuditEventSink

    def select(
        self,
        *,
        session_id: str,
        selected_discord_user_id: int,
    ) -> None:
        operation_id = new_operation_id()
        actor = AdministrationActor.trusted_web_session(session_id)
        try:
            selected = self.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(selected_discord_user_id)),
            )
            if selected is None or selected.status != "active":
                raise AdministrationNotFoundError(
                    f"Unknown web user: {int(selected_discord_user_id)}"
                )
            self.sessions.select_user(
                session_id=session_id,
                selected_app_user_id=selected.id,
            )
            self.audit.record(
                "administration.acting_user.selected",
                context=AuditContext(
                    operation_id=operation_id,
                    subject_user_id=int(selected_discord_user_id),
                ),
                details=actor.audit_details({
                    "selected_app_user_id": selected.id,
                }),
            )
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.acting_user.select_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=selected_discord_user_id,
                error=exc,
            )
            raise

    def clear(
        self,
        *,
        session_id: str,
    ) -> None:
        operation_id = new_operation_id()
        actor = AdministrationActor.trusted_web_session(session_id)
        try:
            self.sessions.clear_selection(
                session_id=session_id,
            )
            self.audit.record(
                "administration.acting_user.cleared",
                context=AuditContext(
                    operation_id=operation_id,
                ),
                details=actor.audit_details(),
            )
        except Exception as exc:
            record_administration_failure(
                self.audit,
                "administration.acting_user.clear_failed",
                operation_id=operation_id,
                actor=actor,
                subject_discord_user_id=None,
                error=exc,
            )
            raise
