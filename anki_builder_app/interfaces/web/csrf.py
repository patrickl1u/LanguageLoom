"""Synchronizer-token protection for state-changing web requests."""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request, status

CSRF_FORM_FIELD = "_csrf_token"
CSRF_HEADER_NAME = "x-csrf-token"


def csrf_token(request: Request) -> str:
    """Return the server-owned token attached by operator-session middleware."""

    token = str(getattr(request.state, "web_csrf_token", "")).strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="missing server-side CSRF token",
        )
    return token


async def require_csrf_token(request: Request) -> None:
    """Reject an unsafe request without its operator-session synchronizer token."""

    expected = csrf_token(request)
    submitted = request.headers.get(CSRF_HEADER_NAME, "").strip()
    if not submitted:
        form = await request.form()
        submitted = str(form.get(CSRF_FORM_FIELD) or "").strip()
    if not submitted or not secrets.compare_digest(submitted, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="invalid CSRF token",
        )
