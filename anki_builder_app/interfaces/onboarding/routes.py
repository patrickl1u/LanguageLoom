"""Capability-authenticated Tailnet onboarding routes."""

from __future__ import annotations

import math
import asyncio
import logging
from typing import TypeVar


from fastapi import APIRouter, Form, HTTPException, Request, WebSocket, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from anki_builder_app.interfaces.vnc_proxy import (
    exact_https_origin,
    serve_registration_vnc,
)
from anki_builder_app.registration.cookies import decode_vnc_cookie, encode_vnc_cookie
from anki_builder_app.registration.models import (
    RegistrationInstance,
    RegistrationSession,
)
from anki_builder_app.registration.operations import registration_operation
from anki_builder_app.user_onboarding.models import OnboardingRequest

from .dependencies import OnboardingRequestDependencies, onboarding_dependencies
from .templating import templates

router = APIRouter()
logger = logging.getLogger(__name__)
ResponseT = TypeVar("ResponseT", bound=Response)

ONBOARDING_SESSION_COOKIE = "anki_builder_onboarding_session"
ONBOARDING_CSRF_COOKIE = "anki_builder_onboarding_csrf"
ONBOARDING_VNC_COOKIE = "anki_builder_onboarding_vnc"


@router.get("/health")
def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@router.get("/claim/{token}", response_class=HTMLResponse)
def claim_page(request: Request, token: str) -> HTMLResponse:
    if not _bounded(token, maximum=512):
        raise HTTPException(status_code=400, detail="Setup link is invalid or expired")
    response = templates.TemplateResponse(
        request,
        "claim.html",
        {"token": token},
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "strict-origin"
    return _protect_response(response)


@router.post("/claim")
def redeem_claim(
    request: Request,
    token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    _require_public_origin(request, dependencies)
    if not _bounded(token, maximum=512):
        return _redirect("/setup", error="Setup link is invalid or expired")
    try:
        session = dependencies.browser_sessions.redeem_claim(
            token,
            session_ttl_seconds=(
                dependencies.config.browser_session_ttl_seconds
            ),
        )
    except (PermissionError, ValueError) as exc:
        _log_public_failure("claim redemption", exc)
        return _redirect("/setup", error="Setup link is invalid or expired")
    response = _redirect("/setup", message="Onboarding session started")
    secure = _secure_cookies(dependencies)
    response.set_cookie(
        ONBOARDING_SESSION_COOKIE,
        session.cookie_value,
        max_age=session.max_age_seconds,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    response.set_cookie(
        ONBOARDING_CSRF_COOKIE,
        session.csrf_token,
        max_age=session.max_age_seconds,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    return response


@router.get("/setup", response_class=HTMLResponse)
def setup_page(
    request: Request,
    message: str = "",
    error: str = "",
) -> HTMLResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _browser_request(request, dependencies)
    active = (
        dependencies.registration.active_session_for_web_session(
            web_session_id=_browser_cookie(request),
            app_user_id=onboarding.app_user_id,
        )
        if onboarding is not None
        else None
    )
    admission = (
        dependencies.registration_lifecycle.registration_status(
            app_user_id=onboarding.app_user_id,
            web_session_id=_browser_cookie(request),
        )
        if onboarding is not None and onboarding.status == "configuring"
        else None
    )
    target = (
        dependencies.targets.target_by_id(onboarding.target_id)
        if onboarding is not None and onboarding.target_id
        else None
    )
    response = templates.TemplateResponse(
        request,
        "setup.html",
        {
            "onboarding": onboarding,
            "csrf_token": request.cookies.get(ONBOARDING_CSRF_COOKIE, ""),
            "active_session": active[0] if active else None,
            "active_instance": active[1] if active else None,
            "registration_admission": admission,
            "registration_status_state": _setup_state(onboarding, admission),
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
            "target": target,
            "languages": tuple(
                dependencies.target_defaults.by_language_pack_id.values()
            ),
            "message": message,
            "error": error,
            "vnc_ws_path": "/setup/vnc",
        },
        status_code=200 if onboarding is not None else 401,
    )
    return _protect_response(response)


@router.post("/setup/language")
def choose_language(
    request: Request,
    csrf_token: str = Form(...),
    language_pack_id: str = Form(...),
    deck_name: str = Form(""),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    if not _bounded(language_pack_id, maximum=100) or not _bounded(
        deck_name, maximum=255, allow_empty=True,
    ):
        return _redirect("/setup", error="Target setup input is invalid")
    try:
        dependencies.onboarding.select_language(
            app_user_id=onboarding.app_user_id,
            language_pack_id=language_pack_id,
            deck_name=deck_name,
        )
    except Exception as exc:
        _log_public_failure("target selection", exc, onboarding.app_user_id)
        return _redirect("/setup", error="Target setup could not be saved")
    return _redirect("/setup", message="Initial study target selected")


@router.post("/setup/registration/start")
def start_registration(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    if onboarding.status != "configuring" or not onboarding.target_id:
        return _redirect("/setup", error="Select an initial language first")
    result = dependencies.registration_lifecycle.request_session(
        app_user_id=onboarding.app_user_id,
        web_session_id=_browser_cookie(request),
        actor_user_id=onboarding.discord_user_id,
    )
    if result.state == "failed":
        return _redirect(
            "/setup",
            error=result.unavailable_reason or "Registration is already active",
        )
    response = _redirect("/setup", message=result.unavailable_reason)
    if result.started and result.session is not None and result.token:
        _set_vnc_cookie(response, dependencies, result.session.id, result.token)
    return response


@router.post("/setup/registration/accept")
def accept_registration(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    result = dependencies.registration_lifecycle.accept_session(
        app_user_id=onboarding.app_user_id,
        web_session_id=_browser_cookie(request),
        actor_user_id=onboarding.discord_user_id,
    )
    if not result.started or result.session is None or not result.token:
        return _redirect(
            "/setup",
            error=result.unavailable_reason or "Registration turn is no longer available",
        )
    response = _redirect("/setup", message="AnkiWeb registration started")
    _set_vnc_cookie(response, dependencies, result.session.id, result.token)
    return response


@router.get("/setup/status")
def setup_status(request: Request) -> JSONResponse:
    """Return one authenticated, cache-free setup progress projection."""

    dependencies = onboarding_dependencies(request)
    onboarding = _browser_request(request, dependencies)
    if onboarding is None:
        raise HTTPException(status_code=401, detail="onboarding session is unavailable")
    state = _setup_state(onboarding, None)
    position = 0
    seconds_remaining = 0
    detail = ""
    if onboarding.status == "configuring":
        admission = dependencies.registration_lifecycle.registration_status(
            app_user_id=onboarding.app_user_id,
            web_session_id=_browser_cookie(request),
        )
        state = _setup_state(onboarding, admission)
        position = admission.position
        seconds_remaining = admission.seconds_remaining
        detail = admission.unavailable_reason
    elif onboarding.status == "syncing":
        if onboarding.sync_error or onboarding.sync_status in {
            "failed", "blocked", "media_failed",
        }:
            detail = onboarding.sync_error or "Anki synchronization needs attention."
    response = JSONResponse({
        "state": state,
        "position": position,
        "seconds_remaining": seconds_remaining,
        "detail": detail,
        "poll_after_seconds": dependencies.registration_config.status_poll_seconds,
    })
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "strict-origin"
    return response


@router.post("/setup/registration/finish")
def finish_registration(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    validated = _validated_registration(request, dependencies, onboarding)
    if validated is None:
        replay = decode_vnc_cookie(
            request.cookies.get(ONBOARDING_VNC_COOKIE, "")
        )
        if replay is not None and dependencies.registration.publication_completed(
            session_id=replay[0], token=replay[1],
            web_session_id=_browser_cookie(request),
            app_user_id=onboarding.app_user_id,
        ):
            response = _redirect(
                "/setup", message="Anki sync and target provisioning are queued",
            )
            _delete_vnc_cookie(response, dependencies)
            return response
        return _redirect(
            "/setup",
            error="Registration session is invalid or expired",
        )
    session, instance = validated
    if not dependencies.registration.begin_finish_session(
        session_id=session.id,
        web_session_id=_browser_cookie(request),
        app_user_id=onboarding.app_user_id,
    ):
        return _redirect(
            "/setup",
            error="Registration session is invalid or expired",
        )
    try:
        with dependencies.gateway.open_session(
            registration_operation(
                instance_id=instance.id,
                app_user_id=onboarding.app_user_id,
                actor_user_id=onboarding.discord_user_id,
                operation_name="onboarding_registration_finish",
            )
        ) as client:
            sync_state = client.invoke("ankiBuilderExportSyncState")
            if not isinstance(sync_state, dict) or not sync_state.get("syncKey"):
                raise RuntimeError(
                    "AnkiWeb login is incomplete; no sync credentials were exported"
                )
            _account, job = dependencies.onboarding.complete_registration(
                app_user_id=onboarding.app_user_id,
                registration_payload=sync_state,
                registration_session_id=session.id,
            )
    except Exception as exc:
        try:
            dependencies.registration_lifecycle.recover_failed_finish(
                session,
                actor_user_id=onboarding.discord_user_id,
            )
        except Exception as cleanup_exc:
            _log_public_failure(
                "registration finish cleanup", cleanup_exc, onboarding.app_user_id,
            )
            return _redirect(
                "/setup",
                error="Registration could not finish and cleanup needs attention",
            )
        _log_public_failure("registration finish", exc, onboarding.app_user_id)
        return _redirect(
            "/setup",
            error="Registration could not finish; review the login and try again",
        )
    response = _redirect(
        "/setup",
        message=f"Anki sync and target provisioning queued ({job.id})",
    )
    _delete_vnc_cookie(response, dependencies)
    return response


@router.post("/setup/registration/cancel")
def cancel_registration(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    active = dependencies.registration.active_session_for_web_session(
        web_session_id=_browser_cookie(request),
        app_user_id=onboarding.app_user_id,
    )
    if active is not None:
        try:
            dependencies.registration_lifecycle.cancel_session(
                session=active[0],
                web_session_id=_browser_cookie(request),
                app_user_id=onboarding.app_user_id,
                actor_user_id=onboarding.discord_user_id,
            )
        except Exception as exc:
            _log_public_failure("registration cleanup", exc, onboarding.app_user_id)
            return _redirect(
                "/setup",
                error="Registration cleanup is temporarily unavailable",
            )
    else:
        dependencies.registration_lifecycle.cancel_waiting_request(
            app_user_id=onboarding.app_user_id,
            web_session_id=_browser_cookie(request),
            actor_user_id=onboarding.discord_user_id,
        )
    response = _redirect("/setup", message="Registration session canceled")
    _delete_vnc_cookie(response, dependencies)
    return response


@router.post("/setup/sync")
def retry_sync(
    request: Request,
    csrf_token: str = Form(...),
) -> RedirectResponse:
    dependencies = onboarding_dependencies(request)
    onboarding = _require_browser_request(request, dependencies, csrf_token)
    try:
        job = dependencies.onboarding.retry_sync(
            app_user_id=onboarding.app_user_id
        )
    except Exception as exc:
        _log_public_failure("sync retry", exc, onboarding.app_user_id)
        return _redirect("/setup", error="Sync retry is temporarily unavailable")
    return _redirect("/setup", message=f"Anki sync queued ({job.id})")


@router.websocket("/setup/vnc")
async def registration_vnc(websocket: WebSocket) -> None:
    dependencies = onboarding_dependencies(websocket)
    if not exact_https_origin(websocket, dependencies.config.public_base_url):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    browser_cookie = websocket.cookies.get(ONBOARDING_SESSION_COOKIE, "")
    onboarding = await asyncio.to_thread(
        dependencies.browser_sessions.resolve_browser_session, browser_cookie,
    )
    vnc_cookie = decode_vnc_cookie(
        websocket.cookies.get(ONBOARDING_VNC_COOKIE, "")
    )
    if onboarding is None or vnc_cookie is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    validated = await asyncio.to_thread(
        dependencies.registration.validate_session_token,
        session_id=vnc_cookie[0],
        token=vnc_cookie[1],
        web_session_id=browser_cookie,
        app_user_id=onboarding.app_user_id,
    )
    if validated is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    session, instance = validated

    def authorization_check() -> bool:
        current = dependencies.browser_sessions.resolve_browser_session(browser_cookie)
        if current is None or current.app_user_id != onboarding.app_user_id:
            return False
        active = dependencies.registration.validate_session_token(
            session_id=vnc_cookie[0], token=vnc_cookie[1],
            web_session_id=browser_cookie, app_user_id=onboarding.app_user_id,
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
        web_session_id=browser_cookie,
        app_user_id=onboarding.app_user_id,
        actor_user_id=onboarding.discord_user_id,
        vnc_token=vnc_cookie[1],
        authorization_check=authorization_check,
        vnc_connect_timeout_seconds=(
            dependencies.registration_config.vnc_connect_timeout_seconds
        ),
    )


def _browser_request(
    request: Request,
    dependencies: OnboardingRequestDependencies,
) -> OnboardingRequest | None:
    return dependencies.browser_sessions.resolve_browser_session(
        _browser_cookie(request)
    )


def _require_browser_request(
    request: Request,
    dependencies: OnboardingRequestDependencies,
    csrf_token: str,
) -> OnboardingRequest:
    _require_public_origin(request, dependencies)
    if not _bounded(csrf_token, maximum=512):
        raise HTTPException(
            status_code=403,
            detail="onboarding CSRF token is invalid or expired",
        )
    onboarding = _browser_request(request, dependencies)
    if onboarding is None:
        raise HTTPException(
            status_code=403,
            detail="onboarding browser session is invalid or expired",
        )
    if not dependencies.browser_sessions.validate_csrf(
        onboarding.app_user_id,
        csrf_token,
    ):
        raise HTTPException(
            status_code=403,
            detail="onboarding CSRF token is invalid or expired",
        )
    return onboarding


def _validated_registration(
    request: Request,
    dependencies: OnboardingRequestDependencies,
    onboarding: OnboardingRequest,
) -> tuple[RegistrationSession, RegistrationInstance] | None:
    cookie = decode_vnc_cookie(
        request.cookies.get(ONBOARDING_VNC_COOKIE, "")
    )
    if cookie is None:
        return None
    return dependencies.registration.validate_session_token(
        session_id=cookie[0],
        token=cookie[1],
        web_session_id=_browser_cookie(request),
        app_user_id=onboarding.app_user_id,
    )


def _browser_cookie(request: Request) -> str:
    return request.cookies.get(ONBOARDING_SESSION_COOKIE, "").strip()


def _setup_state(
    onboarding: OnboardingRequest | None,
    admission: object | None,
) -> str:
    if onboarding is None:
        return ""
    if onboarding.status == "configuring":
        return str(getattr(admission, "state", "") or "configuration_required")
    if onboarding.status == "completed":
        return "ready"
    if onboarding.status == "syncing":
        if onboarding.sync_error or onboarding.sync_status in {
            "failed", "blocked", "media_failed",
        }:
            return "failed"
        if onboarding.sync_status in {"", "idle", "pending"}:
            return "queued_for_sync"
        return "syncing"
    return onboarding.status


def _secure_cookies(dependencies: OnboardingRequestDependencies) -> bool:
    return dependencies.config.public_base_url.startswith("https://")


def _require_public_origin(
    request: Request,
    dependencies: OnboardingRequestDependencies,
) -> None:
    if not exact_https_origin(request, dependencies.config.public_base_url):
        raise HTTPException(status_code=403, detail="browser origin is not allowed")


def _bounded(value: str, *, maximum: int, allow_empty: bool = False) -> bool:
    return len(value) <= maximum and (allow_empty or bool(value.strip()))


def _log_public_failure(
    action: str,
    error: Exception,
    app_user_id: int | None = None,
) -> None:
    logger.warning(
        "Public onboarding %s failed failure=%s",
        action,
        type(error).__name__,
        extra={"app_user_id": app_user_id},
    )


def _protect_response(response: ResponseT) -> ResponseT:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "strict-origin"
    return response


def _delete_vnc_cookie(
    response: RedirectResponse,
    dependencies: OnboardingRequestDependencies,
) -> None:
    response.delete_cookie(
        ONBOARDING_VNC_COOKIE,
        path="/",
        secure=_secure_cookies(dependencies),
        httponly=True,
        samesite="strict",
    )


def _set_vnc_cookie(
    response: RedirectResponse,
    dependencies: OnboardingRequestDependencies,
    session_id: str,
    token: str,
) -> None:
    response.set_cookie(
        ONBOARDING_VNC_COOKIE,
        encode_vnc_cookie(session_id, token),
        max_age=dependencies.registration_config.session_ttl_seconds,
        httponly=True,
        secure=_secure_cookies(dependencies),
        samesite="strict",
        path="/",
    )


def _redirect(path: str, *, message: str = "", error: str = "") -> RedirectResponse:
    from urllib.parse import urlencode

    query = urlencode(
        {key: value for key, value in (("message", message), ("error", error)) if value}
    )
    return _protect_response(RedirectResponse(
        f"{path}?{query}" if query else path,
        status_code=303,
    ))
