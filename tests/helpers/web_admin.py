"""Shared explicit fixtures for thin administration route tests."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from starlette.requests import Request


def admin_request() -> Request:
    """Return a minimal HTTP request for direct route invocation."""

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/admin",
            "query_string": b"",
            "headers": [],
        }
    )


def admin_dependencies() -> SimpleNamespace:
    """Return typed-boundary collaborators as independent mocks."""

    return SimpleNamespace(
        web_config=SimpleNamespace(
            session_cookie_name="anki_session",
            profile_cookie_name="anki_profile",
            cookie_secure=False,
        ),
        user_administration=Mock(),
        identity_migration=Mock(),
        onboarding_decisions=Mock(),
        settings_transfer=Mock(),
        sync_administration=Mock(),
        target_administration=Mock(),
        acting_user_administration=Mock(),
    )
