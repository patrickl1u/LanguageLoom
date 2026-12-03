"""Profile creation, selection, and navigation routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from anki_builder_app.study_profiles.identifiers import build_profile_id
from anki_builder_app.study_profiles.models import DEFAULT_STUDY_PROFILE_ID

from .csrf import require_csrf_token
from .dependencies import web_dependencies
from .page_context import page_context
from .responses import redirect
from .session import selected_web_user_id, set_selected_profile_cookie, web_user_id
from .templating import templates

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def index() -> RedirectResponse:
    """Redirect to the profile/deck selector."""

    return RedirectResponse("/profiles", status_code=303)


@router.get("/profiles", response_class=HTMLResponse)
def profiles_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> Response:
    """Render web user profiles/decks."""

    if selected_web_user_id(request) is None:
        return redirect("/admin/users", error="Select an acting user first")
    dependencies = web_dependencies(request)
    return templates.TemplateResponse(
        request,
        "profiles.html",
        page_context(
            request,
            dependencies,
            message=message,
            error=error,
        ),
    )


@router.post("/profiles", dependencies=[Depends(require_csrf_token)])
def create_profile(
    request: Request,
    display_name: str = Form(...),
    language_pack_id: str = Form(...),
    anki_runtime_id: str = Form(...),
    deck_name: str = Form(...),
    model_name: str = Form(...),
    lookup_deck_name: str = Form(""),
    profile_id: str = Form(""),
) -> RedirectResponse:
    """Create or update a browser-user-owned study profile."""

    dependencies = web_dependencies(request)
    user_id = web_user_id(request)
    cleaned_profile_id = profile_id.strip() or build_profile_id(
        user_id,
        display_name,
        deck_name,
    )
    try:
        profile = dependencies.target_lifecycle.save_owned_target(
            discord_user_id=user_id,
            display_name=display_name,
            language_pack_id=language_pack_id,
            requested_runtime_id=anki_runtime_id,
            deck_name=deck_name,
            model_name=model_name,
            lookup_deck_name=lookup_deck_name,
            target_id=cleaned_profile_id,
        )
    except Exception as exc:
        return redirect("/profiles", error=str(exc))
    response = redirect("/profiles", message="Study target saved")
    set_selected_profile_cookie(
        response,
        dependencies.web_config,
        profile.profile_id,
    )
    return response


@router.post(
    "/profiles/select",
    dependencies=[Depends(require_csrf_token)],
)
def select_profile(
    request: Request,
    profile_id: str = Form(...),
) -> RedirectResponse:
    """Select the active profile for this browser user."""

    dependencies = web_dependencies(request)
    user_id = web_user_id(request)
    cleaned_profile_id = profile_id.strip()
    if cleaned_profile_id == DEFAULT_STUDY_PROFILE_ID:
        dependencies.profiles.clear_profile_selection_for_user(user_id)
    else:
        dependencies.profiles.select_profile_for_user(
            user_id,
            cleaned_profile_id,
        )
    response = redirect("/profiles", message="Study target selected")
    set_selected_profile_cookie(
        response,
        dependencies.web_config,
        cleaned_profile_id,
    )
    return response
