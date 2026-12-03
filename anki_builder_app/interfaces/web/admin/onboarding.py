"""Trusted onboarding-decision routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from anki_builder_app.administration.errors import AdministrationError

from ..csrf import require_csrf_token
from ..dependencies import web_dependencies
from ..responses import redirect
from ..session import administration_actor
from .responses import administration_error_redirect

router = APIRouter()


@router.post(
    "/admin/onboarding/admission/{action}",
    dependencies=[Depends(require_csrf_token)],
)
def set_onboarding_admission(
    request: Request,
    action: str,
) -> RedirectResponse:
    """Pause or resume new self-service claims without affecting active users."""

    if action not in {"pause", "resume"}:
        return redirect("/admin/users", error="Unknown onboarding admission action")
    dependencies = web_dependencies(request)
    try:
        paused = dependencies.onboarding_decisions.set_admission_paused(
            actor=administration_actor(request, dependencies.web_config),
            paused=action == "pause",
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users", exc, prefix="Admission control failed",
        )
    return redirect(
        "/admin/users",
        message=(
            "New self-service onboarding paused"
            if paused
            else "New self-service onboarding resumed"
        ),
    )


@router.post(
    "/admin/onboarding/{app_user_id}/approve",
    dependencies=[Depends(require_csrf_token)],
)
def approve_onboarding_request(
    request: Request,
    app_user_id: int,
) -> RedirectResponse:
    """Approve one Discord-created onboarding request."""

    dependencies = web_dependencies(request)
    try:
        onboarding = dependencies.onboarding_decisions.approve(
            actor=administration_actor(request, dependencies.web_config),
            subject_app_user_id=app_user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Approval failed",
        )
    return redirect(
        "/admin/users",
        message=f"Approved Anki setup for {onboarding.discord_user_id}",
    )


@router.post(
    "/admin/onboarding/{app_user_id}/deny",
    dependencies=[Depends(require_csrf_token)],
)
def deny_onboarding_request(
    request: Request,
    app_user_id: int,
) -> RedirectResponse:
    """Deny one pending Discord-created onboarding request."""

    dependencies = web_dependencies(request)
    try:
        onboarding = dependencies.onboarding_decisions.deny(
            actor=administration_actor(request, dependencies.web_config),
            subject_app_user_id=app_user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Denial failed",
        )
    return redirect(
        "/admin/users",
        message=f"Denied Anki setup for {onboarding.discord_user_id}",
    )
