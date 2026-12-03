"""Trusted user-settings transfer routes."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import RedirectResponse, Response

from anki_builder_app.administration.errors import (
    AdministrationError,
    AdministrationValidationError,
)

from ..csrf import require_csrf_token
from ..dependencies import web_dependencies
from ..responses import redirect
from ..session import administration_actor
from .responses import administration_error_redirect

router = APIRouter()


@router.get("/admin/users/{user_id}/settings/export")
def export_admin_user_settings(request: Request, user_id: int) -> Response:
    """Export app-owned settings for one user as JSON."""

    try:
        bundle = web_dependencies(request).settings_transfer.export(
            subject_discord_user_id=user_id
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Settings export failed",
        )
    filename = f"anki-builder-user-{int(user_id)}-settings.json"
    return Response(
        json.dumps(bundle, indent=2, sort_keys=True),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/admin/users/{user_id}/settings/import",
    dependencies=[Depends(require_csrf_token)],
)
def import_admin_user_settings(
    request: Request,
    user_id: int,
    settings: Annotated[UploadFile, File()],
) -> RedirectResponse:
    """Import app-owned settings into the route-selected user."""

    dependencies = web_dependencies(request)
    try:
        try:
            payload = json.loads(settings.file.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AdministrationValidationError(
                "Settings upload must contain valid UTF-8 JSON."
            ) from exc
        imported = dependencies.settings_transfer.import_settings(
            actor=administration_actor(request, dependencies.web_config),
            subject_discord_user_id=user_id,
            payload=payload,
        )
    except AdministrationError as exc:
        return administration_error_redirect(
            "/admin/users",
            exc,
            prefix="Settings import failed",
        )
    return redirect(
        "/admin/users",
        message=f"Imported {imported} profile setting(s) for {user_id}",
    )
