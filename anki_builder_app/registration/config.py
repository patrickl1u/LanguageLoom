"""Immutable configuration values for browser registration sessions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RegistrationInstanceConfig:
    """One browser-accessible VNC/AnkiConnect registration instance."""

    id: str
    anki_connect_url: str
    vnc_host: str
    vnc_port: int
    deployment_name: str = ""


@dataclass(frozen=True)
class RegistrationConfig:
    """Registration-session settings."""

    instances: tuple[RegistrationInstanceConfig, ...]
    session_ttl_seconds: int
    vnc_connect_timeout_seconds: float
    reset_namespace: str = ""
    waiting_capacity: int = 20
    waiting_presence_seconds: int = 2 * 60
    turn_offer_seconds: int = 60
    status_poll_seconds: int = 5
    max_new_entries_per_hour: int = 5
