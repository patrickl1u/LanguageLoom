"""Trusted canonical-user lifecycle routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from anki_builder_app.administration.errors import AdministrationError

from ..csrf import require_csrf_token
from ..dependencies import web_dependencies
from ..responses import redirect
from ..session import (
    administration_actor,
    selected_web_app_user_id,
    web_session_id,
)
from .responses import administration_error_redirect

router = APIRouter()


@router.post("/admin/users", dependencies=[Depends(require_csrf_token)])
def create_admin_user(
    request: Request,
    user_id: str = Form(...),
    display_name: str = Form(""),
) -> RedirectResponse:
    """Create or update one explicit admin-managed web user."""

    try:
        cleaned_user_id = int(user_id.strip())
    except ValueError:
        return redirect("/admin/users", error="Invalid user id")
    dependencies = web_dependencies(request)
    try:
        dependencies.user_administration.save_user(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=cleaned_user_id,
            display_name=display_name,
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    return redirect(
        "/admin/users",
        message=f"User {cleaned_user_id} saved",
    )


@router.post(
    "/admin/users/{user_id}/name",
    dependencies=[Depends(require_csrf_token)],
)
def update_admin_user_name(
    request: Request,
    user_id: int,
    display_name: str = Form(...),
) -> RedirectResponse:
    """Update one admin user's display name."""

    dependencies = web_dependencies(request)
    try:
        dependencies.user_administration.rename_user(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=user_id,
            display_name=display_name,
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    return redirect("/admin/users", message=f"User {user_id} updated")


@router.post(
    "/admin/users/{user_id}/delete",
    dependencies=[Depends(require_csrf_token)],
)
def delete_admin_user(
    request: Request,
    user_id: int,
    confirm_user_id: str = Form(...),
) -> RedirectResponse:
    """Hard-delete app-owned state without touching physical Anki content."""

    if confirm_user_id.strip() != str(int(user_id)):
        return redirect(
            "/admin/users",
            error=f"Type {user_id} to confirm deletion",
        )
    dependencies = web_dependencies(request)
    try:
        deleted = dependencies.user_administration.delete_user(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)

    config = dependencies.web_config
    response = redirect(
        "/admin/users",
        message=f"Deleted app state for user {user_id}",
    )
    if selected_web_app_user_id(request) == deleted.app_user_id:
        dependencies.acting_user_administration.clear(
            session_id=web_session_id(request, config),
        )
        response.delete_cookie(
            config.profile_cookie_name,
            secure=config.cookie_secure,
            httponly=True,
            samesite="lax",
        )
    return response


@router.post(
    "/admin/users/{user_id}/discord-id",
    dependencies=[Depends(require_csrf_token)],
)
def update_admin_user_discord_id(
    request: Request,
    user_id: int,
    discord_user_id: str = Form(...),
) -> RedirectResponse:
    """Migrate one web/admin user to a corrected Discord user id."""

    try:
        new_user_id = int(discord_user_id.strip())
    except ValueError:
        return redirect("/admin/users", error="Invalid Discord ID")
    dependencies = web_dependencies(request)
    try:
        dependencies.identity_migration.migrate(
            actor=administration_actor(request, dependencies.web_config),
            old_discord_user_id=user_id,
            new_discord_user_id=new_user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Discord ID update failed",
        )
    return redirect(
        "/admin/users",
        message=f"Discord ID updated: {user_id} -> {new_user_id}",
    )
