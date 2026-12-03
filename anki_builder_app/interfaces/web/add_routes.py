"""Add-card routes for the web interface."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from anki_builder_app.deck_content.formatting import render_summary
from anki_builder_app.deck_content.workflows.add_cards import AddCardsWorkflow
from anki_builder_app.deck_content.mutation_results import MutationRecoveryRequiredError
from anki_builder_app.interfaces.anki_write_errors import (
    log_write_failure,
    write_failure_message,
)

from .csrf import require_csrf_token
from .dependencies import web_dependencies
from .page_context import page_context
from .profile_resolution import resolve_target_profile, workflow_scope
from .session import web_user_id
from .templating import templates

router = APIRouter()
LOGGER = logging.getLogger(__name__)


@router.get("/addcards", response_class=HTMLResponse)
def addcards_page(request: Request, message: str = "", error: str = "") -> HTMLResponse:
    """Render the add-card form."""

    dependencies = web_dependencies(request)
    return templates.TemplateResponse(
        request,
        "addcards.html",
        page_context(
            request,
            dependencies,
            message=message,
            error=error,
            terms="",
            result="",
        ),
    )


@router.post("/addcards", response_class=HTMLResponse, dependencies=[Depends(require_csrf_token)])
def addcards_submit(
    request: Request,
    terms: str = Form(...),
    study_target: str = Form(""),
) -> HTMLResponse:
    """Add or update cards in the selected study target."""

    dependencies = web_dependencies(request)
    committed = False
    try:
        profile = resolve_target_profile(request, dependencies, study_target)
        with workflow_scope(
            request,
            dependencies,
            profile_id=profile.profile_id,
            admission_wait_enabled=True,
        ) as container:
            workflow = container.get(AddCardsWorkflow)
            summary = workflow.upsert(
                terms,
                web_user_id(request),
                None,
            )
            committed = True
        result = render_summary(summary).strip() or "No changes."
        context = page_context(
            request,
            dependencies,
            message="Add finished",
            terms=terms,
            result=result,
            selected_target_id=profile.profile_id,
        )
        return templates.TemplateResponse(request, "addcards.html", context)
    except Exception as exc:
        log_write_failure(LOGGER, operation="web_add", error=exc)
        context = page_context(
            request,
            dependencies,
            error=(
                "Cards were saved, but the result could not be displayed. Do not resubmit."
                if committed
                else f"Add failed: {write_failure_message(exc)}"
            ),
            terms=terms,
            result="",
            selected_target_id=study_target,
            retry_disabled=committed or isinstance(exc, MutationRecoveryRequiredError),
        )
        return templates.TemplateResponse(request, "addcards.html", context, status_code=400)
