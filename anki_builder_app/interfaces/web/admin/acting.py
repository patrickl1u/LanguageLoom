"""Trusted acting-user session routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from anki_builder_app.administration.errors import AdministrationError

from ..csrf import require_csrf_token
from ..dependencies import web_dependencies
from ..responses import redirect
from ..session import (
    web_session_id,
)
from .responses import administration_error_redirect

router = APIRouter()


@router.post(
    "/admin/acting-user",
    dependencies=[Depends(require_csrf_token)],
)
def set_acting_user(
    request: Request,
    user_id: str = Form(...),
) -> RedirectResponse:
    """Select the effective canonical user for this operator session."""

    try:
        selected_user_id = int(user_id.strip())
    except ValueError:
        return redirect("/admin/users", error="Invalid user id")
    dependencies = web_dependencies(request)
    try:
        dependencies.acting_user_administration.select(
            session_id=web_session_id(request, dependencies.web_config),
            selected_discord_user_id=selected_user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    response = redirect("/admin/users", message="Acting user updated")
    response.delete_cookie(
        dependencies.web_config.profile_cookie_name,
        secure=dependencies.web_config.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response


@router.post(
    "/admin/acting-user/clear",
    dependencies=[Depends(require_csrf_token)],
)
def clear_acting_user(request: Request) -> RedirectResponse:
    """Clear the server-side acting-user selection."""

    dependencies = web_dependencies(request)
    try:
        dependencies.acting_user_administration.clear(
            session_id=web_session_id(request, dependencies.web_config),
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    response = redirect("/admin/users", message="Acting user cleared")
    response.delete_cookie(
        dependencies.web_config.profile_cookie_name,
        secure=dependencies.web_config.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response
