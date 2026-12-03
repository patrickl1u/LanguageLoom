"""Server-side web operator session helpers."""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request, Response

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.interfaces.web.config import WebConfig
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER
from anki_builder_app.administration.actor import AdministrationActor

from anki_builder_app.administration.operator_sessions import (
    OperatorSessionRepository,
)


def prepare_web_session(
    request: Request,
    config: WebConfig,
    sessions: OperatorSessionRepository,
) -> bool:
    """Resolve canonical operator state and return whether the opaque cookie is new."""

    cookie_session_id = request.cookies.get(config.session_cookie_name, "").strip()
    existing_session = (
        sessions.session_by_id(
            cookie_session_id,
            max_age_seconds=config.session_cookie_max_age_seconds,
        )
        if cookie_session_id
        else None
    )
    session_id = (
        existing_session.session_id
        if existing_session is not None
        else secrets.token_urlsafe(32)
    )
    operator_session = sessions.resolve_session(session_id)
    selected_identity = (
        sessions.identities.identity_for_user(
            operator_session.selected_app_user_id,
            DISCORD_IDENTITY_PROVIDER,
        )
        if operator_session.selected_app_user_id is not None
        else None
    )
    request.state.web_session_id = session_id
    request.state.web_selected_app_user_id = operator_session.selected_app_user_id
    request.state.web_selected_user_id = (
        selected_identity.provider_subject if selected_identity is not None else ""
    )
    request.state.web_user_id = request.state.web_selected_user_id
    request.state.web_csrf_token = operator_session.csrf_token
    return existing_session is None


def ensure_web_session_cookie(
    request: Request,
    response: Response,
    config: WebConfig,
    *,
    set_session_cookie: bool,
) -> None:
    """Set the opaque browser session cookie when it is missing."""

    if set_session_cookie:
        response.set_cookie(
            config.session_cookie_name,
            web_session_id(request, config),
            max_age=config.session_cookie_max_age_seconds,
            httponly=True,
            samesite="lax",
            secure=config.cookie_secure,
        )


def web_session_id(request: Request, config: WebConfig) -> str:
    """Return the opaque web session id."""

    return str(
        getattr(request.state, "web_session_id", "")
        or request.cookies.get(config.session_cookie_name, "")
    ).strip()


def administration_actor(request: Request, config: WebConfig) -> AdministrationActor:
    """Return the anonymous trusted actor for this Tailnet browser session."""

    return AdministrationActor.trusted_web_session(web_session_id(request, config))


def selected_web_app_user_id(request: Request) -> int | None:
    """Return the selected canonical acting user, if any."""

    value = getattr(request.state, "web_selected_app_user_id", None)
    return int(value) if value is not None else None


def web_user_id(request: Request) -> int:
    """Return the explicitly selected Discord user id."""

    raw = str(getattr(request.state, "web_user_id", "")).strip()
    if not raw:
        raise HTTPException(status_code=409, detail="select an acting user first")
    try:
        return int(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid effective operator identity") from exc


def selected_web_user_id(request: Request) -> int | None:
    """Return the selected Discord acting user, if any."""

    raw = str(getattr(request.state, "web_selected_user_id", "")).strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid selected operator identity") from exc


def selected_profile_id(request: Request, config: WebConfig) -> str:
    """Return the selected profile id from the browser cookie."""

    return request.cookies.get(config.profile_cookie_name, "").strip()


def set_selected_profile_cookie(response: Response, config: WebConfig, profile_id: str) -> None:
    """Persist the selected profile id in the browser."""

    response.set_cookie(
        config.profile_cookie_name,
        profile_id,
        max_age=config.session_cookie_max_age_seconds,
        httponly=True,
        samesite="lax",
        secure=config.cookie_secure,
    )


def active_profile(
    request: Request,
    config: WebConfig,
    repository: StudyProfileRepository,
    fallback_profile: StudyProfile,
) -> StudyProfile:
    """Return the active profile for this browser session."""

    explicit_profile_id = selected_profile_id(request, config)
    if explicit_profile_id:
        profile = repository.profile_by_id(explicit_profile_id)
        if profile is not None and _can_use_profile(profile, web_user_id(request)):
            return profile

    user_id = web_user_id(request)
    selected = repository.selected_profile_for_user(user_id)
    if selected is not None:
        return selected
    return repository.default_profile(fallback_profile)


def request_context_for_web(
    request: Request,
    profile_id: str | None = None,
) -> DiscordRequestContext:
    """Return a composition request context for a web workflow call."""

    return DiscordRequestContext(
        user_id=web_user_id(request),
        profile_id=profile_id or None,
    )


def _can_use_profile(profile: StudyProfile, user_id: int) -> bool:
    return profile.owner_user_id is None or profile.owner_user_id == user_id
