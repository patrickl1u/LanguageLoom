"""Registration-session domain models."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RegistrationInstance:
    """A configured registration instance."""

    id: str
    anki_connect_url: str
    vnc_host: str
    vnc_port: int
    lifecycle_status: str
    reserved_session_id: str
    cleanup_error: str
    updated_at: str


@dataclass(frozen=True)
class RegistrationSession:
    """One active or historical browser registration session."""

    id: str
    web_session_id: str
    app_user_id: int
    instance_id: str
    status: str
    started_at: str
    last_seen_at: str
    ended_at: str


@dataclass(frozen=True)
class RegistrationStartResult:
    """Current durable admission state for one registration user."""

    started: bool
    session: RegistrationSession | None
    instance: RegistrationInstance | None
    token: str = ""
    unavailable_reason: str = ""
    state: str = ""
    request_id: str = ""
    position: int = 0
    seconds_remaining: int = 0


@dataclass(frozen=True)
class RegistrationCleanupClaim:
    """Exclusive lease for resetting one quarantined registration instance."""

    instance: RegistrationInstance
    claim_token: str
    app_user_id: int | None


@dataclass(frozen=True)
class RegistrationResetTicket:
    """The one old pod a cleanup attempt is allowed to replace."""

    instance_id: str
    deployment_uid: str
    pod_name: str
    pod_uid: str
