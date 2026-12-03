"""Reset-before-release orchestration for shared registration instances."""

from __future__ import annotations

from .models import (
    RegistrationSession,
    RegistrationStartResult,
)
from .ports import RegistrationRepository


class RegistrationLifecycleService:
    """Reserve or quarantine desktops without blocking a request on cleanup.

    The private gateway replaces quarantined pods in the background. Request
    handlers never acquire Anki merely to clean up a dead registration desktop.
    """

    def __init__(
        self,
        repository: RegistrationRepository,
    ) -> None:
        self.repository = repository

    def request_session(
        self,
        *,
        app_user_id: int,
        web_session_id: str,
        actor_user_id: int,
    ) -> RegistrationStartResult:
        """Join or resume the durable registration queue."""
        return self.repository.request_session(
            app_user_id=app_user_id,
            web_session_id=web_session_id,
        )

    def registration_status(
        self, *, app_user_id: int, web_session_id: str,
    ) -> RegistrationStartResult:
        """Refresh presence and project this user's durable position or turn."""
        return self.repository.registration_status(
            app_user_id=app_user_id, web_session_id=web_session_id,
        )

    def accept_session(
        self, *, app_user_id: int, web_session_id: str, actor_user_id: int,
    ) -> RegistrationStartResult:
        """Accept a live offer and begin the bounded interactive session."""
        return self.repository.accept_session(
            app_user_id=app_user_id, web_session_id=web_session_id,
        )

    def cancel_waiting_request(
        self, *, app_user_id: int, web_session_id: str, actor_user_id: int,
    ) -> bool:
        """Leave the queue or decline an offered, still-clean desktop."""
        return self.repository.cancel_waiting_request(
            app_user_id=app_user_id, web_session_id=web_session_id,
        )

    def cancel_session(
        self,
        *,
        session: RegistrationSession,
        web_session_id: str,
        app_user_id: int,
        actor_user_id: int,
    ) -> bool:
        """Cancel access and leave the desktop quarantined for trusted cleanup."""

        requested = self.repository.require_cleanup(
            session_id=session.id,
            web_session_id=web_session_id,
            app_user_id=app_user_id,
            terminal_status="canceled",
        )
        return requested

    def expire_session(
        self,
        *,
        session: RegistrationSession,
        web_session_id: str,
        app_user_id: int,
        actor_user_id: int,
    ) -> bool:
        """Expire access without releasing the used desktop."""

        requested = self.repository.require_cleanup(
            session_id=session.id,
            web_session_id=web_session_id,
            app_user_id=app_user_id,
            terminal_status="expired",
        )
        return requested

    def recover_instance(self, instance_id: str, *, actor_user_id: int) -> bool:
        """Confirm this desktop is queued for background recovery."""

        self.repository.mark_expired_sessions_for_cleanup()
        return instance_id in self.repository.cleanup_required_instance_ids()

    def recover_failed_finish(
        self,
        session: RegistrationSession,
        *,
        actor_user_id: int,
    ) -> None:
        """Return a failed save to active state or quarantine it after expiry."""

        self.repository.recover_failed_finish(session)
