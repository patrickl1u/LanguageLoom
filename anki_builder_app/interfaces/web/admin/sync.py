"""Trusted user-sync routes."""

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
    "/admin/users/{user_id}/sync",
    dependencies=[Depends(require_csrf_token)],
)
def sync_admin_user(request: Request, user_id: int) -> RedirectResponse:
    """Queue sync for one registered user."""

    dependencies = web_dependencies(request)
    try:
        job = dependencies.sync_administration.enqueue_user(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=user_id,
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    return redirect(
        "/admin/users",
        message=f"Queued sync job {job.id} for {user_id}",
    )


@router.post("/admin/sync-all", dependencies=[Depends(require_csrf_token)])
def sync_all_registered_users(request: Request) -> RedirectResponse:
    """Queue sync for every active registered Anki account."""

    dependencies = web_dependencies(request)
    try:
        jobs = dependencies.sync_administration.enqueue_all(
            actor=administration_actor(request, dependencies.web_config)
        )
    except AdministrationError as exc:
        return administration_error_redirect("/admin/users", exc)
    return redirect(
        "/admin/users",
        message=f"Queued sync for {len(jobs)} registered user(s)",
    )


@router.post(
    "/admin/sync-queue/run",
    dependencies=[Depends(require_csrf_token)],
)
def run_sync_queue(request: Request) -> RedirectResponse:
    """Run one sync queue cycle immediately."""

    dependencies = web_dependencies(request)
    try:
        processed = dependencies.sync_administration.run_once(
            actor=administration_actor(request, dependencies.web_config),
            max_jobs=3,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/sync-queue",
            exc,
            prefix="Queue run failed",
        )
    return redirect(
        "/admin/sync-queue",
        message=f"Processed {len(processed)} job(s)",
    )
