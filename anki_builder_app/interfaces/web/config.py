"""Immutable configuration values for the FastAPI web adapter."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WebConfig:
    """FastAPI web adapter settings."""

    host: str
    port: int
    session_cookie_name: str
    profile_cookie_name: str
    cookie_secure: bool
    session_cookie_max_age_seconds: int
    default_profile_language_pack_id: str
    sync_queue_enabled: bool
    sync_queue_poll_interval_seconds: int
    sync_queue_max_concurrent_runtimes: int
    activity_application_id: str = ""
