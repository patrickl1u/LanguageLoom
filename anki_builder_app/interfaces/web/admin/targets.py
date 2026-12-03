"""Trusted study-target lifecycle routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from anki_builder_app.administration.errors import AdministrationError

from ..csrf import require_csrf_token
from ..dependencies import web_dependencies
from ..responses import redirect
from ..session import administration_actor
from .responses import administration_error_redirect

router = APIRouter()


@router.post(
    "/admin/users/{user_id}/targets/{target_id}/delete",
    dependencies=[Depends(require_csrf_token)],
)
def delete_admin_user_target(
    request: Request,
    user_id: int,
    target_id: str,
    confirm_target_id: str = Form(...),
) -> RedirectResponse:
    """Delete target metadata while retaining its Anki deck and cards."""

    cleaned_target_id = target_id.strip()
    if confirm_target_id.strip() != cleaned_target_id:
        return redirect(
            "/admin/users",
            error=f"Type {cleaned_target_id} to confirm target deletion",
        )
    dependencies = web_dependencies(request)
    try:
        result = dependencies.target_administration.delete(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=user_id,
            target_id=cleaned_target_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Target deletion failed",
        )
    return redirect(
        "/admin/users",
        message=(
            f"Deleted target {result.profile.profile_id} for user {user_id}; "
            f"Anki deck {result.profile.deck_name} and its cards were retained"
        ),
    )
