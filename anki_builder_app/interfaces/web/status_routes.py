"""Anki status and synchronization routes for the web interface."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from anki_builder_app.deck_content.workflows.anki_status import AnkiStatusWorkflow

from .account_operations import account_for_discord_user, enqueue_account_sync
from .csrf import require_csrf_token
from .dependencies import web_dependencies
from .page_context import page_context
from .profile_resolution import workflow_scope
from .responses import redirect
from .session import web_user_id
from .templating import templates

router = APIRouter()


@router.get("/status", response_class=HTMLResponse)
def status_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render Anki status for the active profile."""

    dependencies = web_dependencies(request)
    status_text = ""
    try:
        with workflow_scope(request, dependencies) as container:
            status_text = container.get(AnkiStatusWorkflow).check_status()
    except Exception as exc:
        error = error or str(exc)
    return templates.TemplateResponse(
        request,
        "status.html",
        page_context(
            request,
            dependencies,
            message=message,
            error=error,
            status_text=status_text,
        ),
    )


@router.post("/sync", dependencies=[Depends(require_csrf_token)])
def sync_now(request: Request) -> RedirectResponse:
    """Queue Anki sync for the effective registered user."""

    dependencies = web_dependencies(request)
    user_id = web_user_id(request)
    account = account_for_discord_user(
        dependencies.identities,
        dependencies.accounts,
        user_id,
    )
    if account is None or account.registration_status != "registered":
        return redirect(
            "/status",
            error="AnkiWeb registration is required before syncing.",
        )
    job = enqueue_account_sync(
        dependencies.sync_queue,
        dependencies.profiles,
        account,
    )
    return redirect(
        "/admin/sync-queue",
        message=f"Queued Anki sync job {job.id}",
    )
