"""Anki registration HTTP and WebSocket routes."""

from __future__ import annotations

import asyncio

from dataclasses import asdict
import math

from fastapi import APIRouter, Depends, Form, Request, WebSocket, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from anki_builder_app.interfaces.vnc_proxy import (
    same_origin,
    serve_registration_vnc,
)
from anki_builder_app.registration.cookies import decode_vnc_cookie, encode_vnc_cookie
from anki_builder_app.registration.operations import registration_operation
from anki_builder_app.study_profiles.identifiers import default_language_profile_id
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults

from .account_operations import (
    app_user_id_for_discord_user,
    discord_user_id_for_app_user,
    ensure_app_user_id_for_discord_user,
)
from .csrf import require_csrf_token
from .dependencies import WebRequestDependencies, web_dependencies
from .page_context import page_context
from .session import (
    set_selected_profile_cookie,
    web_session_id,
    web_user_id,
)
from .responses import redirect
from .templating import templates

router = APIRouter()

REGISTRATION_VNC_COOKIE = "anki_builder_registration_vnc"
REGISTRATION_ROUTE = "/admin/anki-registration"


@router.get(REGISTRATION_ROUTE, response_class=HTMLResponse)
def registration_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    """Render registration state and browser VNC panel."""

    dependencies = web_dependencies(request)
    return templates.TemplateResponse(
        request,
        "registration.html",
        _registration_context(
            request,
            dependencies,
            message=message,
            error=error,
        ),
    )


@router.get(f"{REGISTRATION_ROUTE}/status")
def registration_status(request: Request) -> JSONResponse:
    """Refresh a private operator-selected user's queue presence."""

    dependencies = web_dependencies(request)
    app_user_id = app_user_id_for_discord_user(
        dependencies.identities, web_user_id(request),
    )
    if app_user_id is None:
        result = None
    else:
        result = dependencies.registration_lifecycle.registration_status(
            app_user_id=app_user_id,
            web_session_id=web_session_id(request, dependencies.web_config),
        )
    response = JSONResponse({
        "state": result.state if result is not None else "",
        "position": result.position if result is not None else 0,
        "seconds_remaining": result.seconds_remaining if result is not None else 0,
        "detail": result.unavailable_reason if result is not None else "",
        "poll_after_seconds": dependencies.registration_config.status_poll_seconds,
    })
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/start",
    dependencies=[Depends(require_csrf_token)],
)
def start_registration(request: Request) -> RedirectResponse:
    """Acquire a registration instance and issue a short-lived VNC cookie."""

    dependencies = web_dependencies(request)
    config = dependencies.web_config
    user_id = web_user_id(request)
    app_user_id = ensure_app_user_id_for_discord_user(
        dependencies.identities,
        user_id,
    )
    result = dependencies.registration_lifecycle.request_session(
        app_user_id=app_user_id,
        web_session_id=web_session_id(request, config),
        actor_user_id=user_id,
    )
    if result.state == "failed":
        return redirect(
            REGISTRATION_ROUTE,
            error=result.unavailable_reason or "Registration is already active",
        )
    response = redirect(REGISTRATION_ROUTE, message=result.unavailable_reason)
    if result.started and result.session is not None and result.token:
        _set_vnc_cookie(
            response, secure=config.cookie_secure,
            max_age=dependencies.registration_config.session_ttl_seconds,
            session_id=result.session.id, token=result.token,
        )
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/accept",
    dependencies=[Depends(require_csrf_token)],
)
def accept_registration(request: Request) -> RedirectResponse:
    """Accept a ready turn and start the bounded VNC session."""

    dependencies = web_dependencies(request)
    config = dependencies.web_config
    user_id = web_user_id(request)
    app_user_id = ensure_app_user_id_for_discord_user(dependencies.identities, user_id)
    result = dependencies.registration_lifecycle.accept_session(
        app_user_id=app_user_id,
        web_session_id=web_session_id(request, config),
        actor_user_id=user_id,
    )
    if not result.started or result.session is None or not result.token:
        return redirect(
            REGISTRATION_ROUTE,
            error=result.unavailable_reason or "Registration turn is no longer available",
        )
    response = redirect(REGISTRATION_ROUTE, message="Registration session started")
    _set_vnc_cookie(
        response, secure=config.cookie_secure,
        max_age=dependencies.registration_config.session_ttl_seconds,
        session_id=result.session.id, token=result.token,
    )
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/finish",
    dependencies=[Depends(require_csrf_token)],
)
def finish_registration(
    request: Request,
    display_name: str = Form(...),
    language_pack_id: str = Form(...),
    deck_name: str = Form(...),
    model_name: str = Form(...),
    lookup_deck_name: str = Form(""),
    profile_id: str = Form(""),
) -> RedirectResponse:
    """Persist AnkiWeb registration metadata and enqueue a user sync job."""

    dependencies = web_dependencies(request)
    config = dependencies.web_config
    cookie = decode_vnc_cookie(request.cookies.get(REGISTRATION_VNC_COOKIE, ""))
    if cookie is None:
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration session token is missing",
        )
    user_id = web_user_id(request)
    app_user_id = app_user_id_for_discord_user(
        dependencies.identities,
        user_id,
    )
    if app_user_id is None:
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration session owner is missing",
        )
    validated = dependencies.registration.validate_session_token(
        session_id=cookie[0],
        token=cookie[1],
        web_session_id=web_session_id(request, config),
        app_user_id=app_user_id,
    )
    if validated is None:
        if dependencies.registration.publication_completed(
            session_id=cookie[0], token=cookie[1],
            web_session_id=web_session_id(request, config),
            app_user_id=app_user_id,
        ):
            response = redirect(
                "/profiles", message="Anki account connection is already queued",
            )
            _delete_vnc_cookie(response, config.cookie_secure)
            return response
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration session token is invalid or expired",
        )
    session, instance = validated
    if session.app_user_id != app_user_id:
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration session belongs to another browser user",
        )

    if not dependencies.registration.begin_finish_session(
        session_id=session.id,
        web_session_id=web_session_id(request, config),
        app_user_id=app_user_id,
    ):
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration session token is invalid or expired",
        )

    expected_account = dependencies.accounts.account_for_user(app_user_id)
    try:
        with dependencies.anki_gateway_client_factory.open_session(
            registration_operation(
                instance_id=instance.id,
                app_user_id=app_user_id,
                actor_user_id=user_id,
                operation_name="registration_finish",
            )
        ) as registration_client:
            sync_state = registration_client.invoke("ankiBuilderExportSyncState")

            selected_profile = _registration_profile_for_user(
                repository=dependencies.profiles,
                user_id=user_id,
                selected_language_pack_id=language_pack_id,
                display_name=display_name,
                deck_name=deck_name,
                model_name=model_name,
                lookup_deck_name=lookup_deck_name,
                profile_id=profile_id,
                anki_runtime_id=(
                    expected_account.anki_runtime_id
                    if expected_account is not None
                    else dependencies.bot_config.anki_runtime_id
                ),
                target_defaults=dependencies.target_defaults,
            )
            publication = dependencies.registration_publication.publish(
                discord_user_id=user_id,
                app_user_id=app_user_id,
                expected_account=expected_account,
                profile=selected_profile,
                display_label=display_name.strip() or f"Discord User {user_id}",
                registration_payload=sync_state or {},
                registration_session_id=session.id,
            )
    except Exception as exc:
        try:
            dependencies.registration_lifecycle.recover_failed_finish(
                session,
                actor_user_id=user_id,
            )
        except Exception as cleanup_exc:
            return redirect(
                REGISTRATION_ROUTE,
                error=(
                    f"Could not finish AnkiWeb registration: {exc}; "
                    f"cleanup failed: {cleanup_exc}"
                ),
            )
        return redirect(
            REGISTRATION_ROUTE,
            error=f"Could not finish AnkiWeb registration: {exc}",
        )

    preparing = publication.account.registration_status == "syncing"
    response = redirect(
        "/profiles",
        message=(
            "Preparing your Anki account in an isolated profile. "
            "Cards become available after the collection download and setup. "
            "Previous local data, if any, stays separate and is not uploaded."
            if preparing
            else "Anki account reconnected and sync queued"
        ),
    )
    response.delete_cookie(
        REGISTRATION_VNC_COOKIE,
        path=REGISTRATION_ROUTE,
        secure=config.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    set_selected_profile_cookie(response, config, publication.target.target_id)
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/cancel",
    dependencies=[Depends(require_csrf_token)],
)
def cancel_registration(request: Request) -> RedirectResponse:
    """Cancel this browser session's active registration flow."""

    dependencies = web_dependencies(request)
    config = dependencies.web_config
    app_user_id = app_user_id_for_discord_user(
        dependencies.identities,
        web_user_id(request),
    )
    if app_user_id is not None:
        active = dependencies.registration.active_session_for_web_session(
            web_session_id=web_session_id(request, config),
            app_user_id=app_user_id,
        )
        if active is not None:
            try:
                dependencies.registration_lifecycle.cancel_session(
                    session=active[0],
                    web_session_id=web_session_id(request, config),
                    app_user_id=app_user_id,
                    actor_user_id=web_user_id(request),
                )
            except Exception as exc:
                return redirect(
                    REGISTRATION_ROUTE,
                    error=f"Registration cleanup failed: {exc}",
                )
        else:
            dependencies.registration_lifecycle.cancel_waiting_request(
                app_user_id=app_user_id,
                web_session_id=web_session_id(request, config),
                actor_user_id=web_user_id(request),
            )
    response = redirect(
        REGISTRATION_ROUTE,
        message="Registration session canceled",
    )
    _delete_vnc_cookie(response, config.cookie_secure)
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/reset",
    dependencies=[Depends(require_csrf_token)],
)
def reset_registration(request: Request) -> RedirectResponse:
    """Reset this browser session's active registration instance."""

    dependencies = web_dependencies(request)
    config = dependencies.web_config
    app_user_id = app_user_id_for_discord_user(
        dependencies.identities,
        web_user_id(request),
    )
    if app_user_id is None:
        return redirect(
            REGISTRATION_ROUTE,
            error="No active registration session",
        )
    active = dependencies.registration.active_session_for_web_session(
        web_session_id=web_session_id(request, config),
        app_user_id=app_user_id,
    )
    if active is None:
        return redirect(
            REGISTRATION_ROUTE,
            error="No active registration session",
        )
    session, _instance = active
    user_id = web_user_id(request)
    try:
        dependencies.registration_lifecycle.cancel_session(
            session=session,
            web_session_id=web_session_id(request, config),
            app_user_id=app_user_id,
            actor_user_id=user_id,
        )
    except Exception as exc:
        return redirect(
            REGISTRATION_ROUTE,
            error=f"Registration reset failed: {exc}",
        )
    response = redirect(REGISTRATION_ROUTE, message="Registration reset queued")
    _delete_vnc_cookie(response, config.cookie_secure)
    return response


@router.post(
    f"{REGISTRATION_ROUTE}/instances/{{instance_id}}/recover",
    dependencies=[Depends(require_csrf_token)],
)
def recover_registration_instance(
    request: Request,
    instance_id: str,
) -> RedirectResponse:
    """Retry cleanup for one quarantined shared registration instance."""

    dependencies = web_dependencies(request)
    try:
        recovered = dependencies.registration_lifecycle.recover_instance(
            instance_id,
            actor_user_id=web_user_id(request),
        )
    except Exception as exc:
        return redirect(
            REGISTRATION_ROUTE,
            error=f"Registration instance recovery failed: {exc}",
        )
    if not recovered:
        return redirect(
            REGISTRATION_ROUTE,
            error="Registration instance is not awaiting cleanup",
        )
    return redirect(
        REGISTRATION_ROUTE,
        message=f"Registration instance {instance_id} queued for background reset",
    )


@router.websocket(f"{REGISTRATION_ROUTE}/vnc")
async def registration_vnc(websocket: WebSocket) -> None:
    """Proxy browser WebSocket traffic to the private VNC TCP port."""

    if not same_origin(websocket):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    dependencies = web_dependencies(websocket)
    config = dependencies.web_config
    web_sid = websocket.cookies.get(config.session_cookie_name, "").strip()
    cookie = decode_vnc_cookie(
        websocket.cookies.get(REGISTRATION_VNC_COOKIE, "")
    )
    if not web_sid or cookie is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    operator_session = await asyncio.to_thread(
        dependencies.operator_sessions.session_by_id, web_sid,
        max_age_seconds=config.session_cookie_max_age_seconds,
    )
    if operator_session is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    app_user_id = operator_session.effective_app_user_id
    if app_user_id is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    validated = await asyncio.to_thread(
        dependencies.registration.validate_session_token,
        session_id=cookie[0],
        token=cookie[1],
        web_session_id=web_sid,
        app_user_id=app_user_id,
    )
    if validated is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    session, instance = validated
    actor_user_id = await asyncio.to_thread(
        discord_user_id_for_app_user, dependencies.identities, app_user_id,
    )
    if actor_user_id is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    def authorization_check() -> bool:
        current = dependencies.operator_sessions.session_by_id(
            web_sid, max_age_seconds=config.session_cookie_max_age_seconds,
        )
        if current is None or current.effective_app_user_id != app_user_id:
            return False
        active = dependencies.registration.validate_session_token(
            session_id=cookie[0], token=cookie[1],
            web_session_id=web_sid, app_user_id=app_user_id,
        )
        return active is not None and (
            active[1].id, active[1].vnc_host, active[1].vnc_port
        ) == (instance.id, instance.vnc_host, instance.vnc_port)

    await serve_registration_vnc(
        websocket,
        repository=dependencies.registration,
        lifecycle=dependencies.registration_lifecycle,
        session=session,
        instance=instance,
        web_session_id=web_sid,
        app_user_id=app_user_id,
        actor_user_id=actor_user_id,
        vnc_token=cookie[1],
        authorization_check=authorization_check,
        vnc_connect_timeout_seconds=(
            dependencies.registration_config.vnc_connect_timeout_seconds
        ),
    )


def _registration_context(
    request: Request,
    dependencies: WebRequestDependencies,
    **extra: object,
) -> dict[str, object]:
    config = dependencies.web_config
    web_sid = web_session_id(request, config)
    user_id = web_user_id(request)
    app_user_id = app_user_id_for_discord_user(
        dependencies.identities,
        user_id,
    )
    active = (
        dependencies.registration.active_session_for_web_session(
            web_session_id=web_sid,
            app_user_id=app_user_id,
        )
        if app_user_id is not None
        else None
    )
    admission = (
        dependencies.registration_lifecycle.registration_status(
            app_user_id=app_user_id,
            web_session_id=web_sid,
        )
        if app_user_id is not None
        else None
    )
    sessions = [
        {
            **asdict(session),
            "user_id": discord_user_id_for_app_user(
                dependencies.identities,
                session.app_user_id,
            ),
        }
        for session in dependencies.registration.active_sessions()
    ]
    return {
        **page_context(request, dependencies),
        "registration_enabled": bool(dependencies.registration.list_instances()),
        "instances": dependencies.registration.list_instances(),
        "active_session": active[0] if active else None,
        "active_instance": active[1] if active else None,
        "registration_admission": admission,
        "registration_status_poll_seconds": (
            dependencies.registration_config.status_poll_seconds
        ),
        "vnc_session_timeout_seconds": (
            math.ceil(
                dependencies.registration.session_seconds_remaining(active[0])
            )
            if active
            else 0
        ),
        "active_sessions": sessions,
        "registration_user_id": user_id,
        "registration_account": (
            dependencies.accounts.account_for_user(app_user_id)
            if app_user_id is not None else None
        ),
        "retained_profile_count": (
            dependencies.accounts.retained_profile_count(app_user_id)
            if app_user_id is not None else 0
        ),
        "vnc_ws_path": f"{REGISTRATION_ROUTE}/vnc",
        **extra,
    }


def _registration_profile_for_user(
    *,
    repository: StudyProfileRepository,
    user_id: int,
    selected_language_pack_id: str,
    display_name: str,
    deck_name: str,
    model_name: str,
    lookup_deck_name: str,
    profile_id: str,
    anki_runtime_id: str,
    target_defaults: StudyTargetDefaults,
) -> StudyProfile:
    selected_defaults = target_defaults.for_language(selected_language_pack_id)
    existing = repository.default_profile_for_user_language(
        user_id,
        selected_defaults.language_pack_id,
    )
    selected_profile_id = (
        existing.profile_id
        if existing is not None
        else profile_id.strip()
        or default_language_profile_id(
            user_id,
            selected_defaults.language_pack_id,
        )
    )
    return StudyProfile(
        profile_id=selected_profile_id,
        display_name=display_name.strip() or selected_defaults.display_name,
        anki_runtime_id=anki_runtime_id,
        deck_name=deck_name.strip() or selected_defaults.deck_name,
        model_name=model_name.strip() or selected_defaults.model_name,
        lookup_deck_name=lookup_deck_name.strip(),
        source_language=selected_defaults.source_language,
        target_language=selected_defaults.target_language,
        language_pack_id=selected_defaults.language_pack_id,
        card_template_id=selected_defaults.card_template_id,
        owner_user_id=user_id,
    )


def _delete_vnc_cookie(
    response: RedirectResponse,
    secure: bool,
) -> None:
    response.delete_cookie(
        REGISTRATION_VNC_COOKIE,
        path=REGISTRATION_ROUTE,
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def _set_vnc_cookie(
    response: RedirectResponse,
    *,
    secure: bool,
    max_age: int,
    session_id: str,
    token: str,
) -> None:
    response.set_cookie(
        REGISTRATION_VNC_COOKIE,
        encode_vnc_cookie(session_id, token),
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path=REGISTRATION_ROUTE,
    )
