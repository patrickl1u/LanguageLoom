"""Application-facing persistence contract for browser registration."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from .models import (
    RegistrationCleanupClaim,
    RegistrationInstance,
    RegistrationSession,
    RegistrationStartResult,
)


class RegistrationRepository(Protocol):
    """Registration state consumed by application and interface layers."""

    def list_instances(self) -> tuple[RegistrationInstance, ...]: ...

    def active_sessions(self) -> tuple[RegistrationSession, ...]: ...

    def active_session_for_web_session(
        self,
        *,
        web_session_id: str,
        app_user_id: int,
    ) -> tuple[RegistrationSession, RegistrationInstance] | None: ...

    def request_session(
        self,
        *,
        app_user_id: int,
        web_session_id: str,
    ) -> RegistrationStartResult: ...

    def registration_status(
        self,
        *,
        app_user_id: int,
        web_session_id: str,
    ) -> RegistrationStartResult: ...

    def accept_session(
        self,
        *,
        app_user_id: int,
        web_session_id: str,
    ) -> RegistrationStartResult: ...

    def cancel_waiting_request(
        self,
        *,
        app_user_id: int,
        web_session_id: str,
    ) -> bool: ...

    def validate_session_token(
        self,
        *,
        session_id: str,
        token: str,
        web_session_id: str,
        app_user_id: int,
    ) -> tuple[RegistrationSession, RegistrationInstance] | None: ...

    def claim_vnc_connection(
        self, *, session_id: str, token: str, web_session_id: str, app_user_id: int,
    ) -> str | None: ...

    def vnc_connection_is_active(self, connection_id: str) -> bool: ...

    def release_vnc_connection(self, connection_id: str) -> None: ...

    def begin_finish_session(
        self,
        *,
        session_id: str,
        web_session_id: str,
        app_user_id: int,
    ) -> bool: ...

    def publication_completed(
        self,
        *,
        session_id: str,
        token: str,
        web_session_id: str,
        app_user_id: int,
    ) -> bool: ...

    def finish_session(self, session_id: str, app_user_id: int) -> None: ...

    def recover_failed_finish(self, session: RegistrationSession) -> bool: ...

    def require_cleanup(
        self,
        *,
        session_id: str,
        web_session_id: str,
        app_user_id: int,
        terminal_status: str,
    ) -> bool: ...

    def session_seconds_remaining(
        self,
        session: RegistrationSession,
        *,
        now: datetime | None = None,
    ) -> float: ...

    def mark_expired_sessions_for_cleanup(self) -> None: ...

    def cleanup_required_instance_ids(self) -> tuple[str, ...]: ...

    def claim_instance_cleanup(
        self,
        instance_id: str,
        *,
        lease_seconds: int = ...,
    ) -> RegistrationCleanupClaim | None: ...

    def fail_instance_cleanup(
        self,
        claim: RegistrationCleanupClaim,
        error: str,
    ) -> bool: ...
