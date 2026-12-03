"""Shared server-rendered page context for web feature routers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from fastapi import Request

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import (
    DEFAULT_STUDY_PROFILE_ID,
    StudyProfile,
)
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.defaults import StudyTargetDefaults
from anki_builder_app.users import AnkiRuntime

from .csrf import csrf_token
from .dependencies import WebRequestDependencies
from .session import (
    active_profile,
    selected_profile_id,
    selected_web_app_user_id,
    selected_web_user_id,
    web_session_id,
    web_user_id,
)


def page_context(
    request: Request,
    dependencies: WebRequestDependencies,
    *,
    profile_inventory: Sequence[StudyProfile] | None = None,
    runtime_inventory: Sequence[AnkiRuntime] | None = None,
    **extra: object,
) -> dict[str, object]:
    config = dependencies.web_config
    context_extra = dict(extra)
    requested_target_id = context_extra.pop("selected_target_id", "")
    inventory = tuple(profile_inventory) if profile_inventory is not None else None
    profiles = (
        available_profiles_from_inventory(
            inventory,
            web_user_id(request),
            dependencies.bot_config,
        )
        if inventory is not None
        else available_profiles(
            dependencies.profiles,
            web_user_id(request),
            dependencies.bot_config,
        )
    )
    profile = active_profile(
        request,
        config,
        dependencies.profiles,
        default_study_profile(dependencies.bot_config),
    )
    selected_target_id = str(
        requested_target_id
        or selected_profile_id(request, config)
        or profile.profile_id
    )
    if profiles and selected_target_id not in {
        target.profile_id for target in profiles
    }:
        selected_target_id = profile.profile_id
    profile = next(
        (target for target in profiles if target.profile_id == selected_target_id),
        profile,
    )
    form_defaults = dependencies.target_defaults.for_language(
        config.default_profile_language_pack_id
    )
    return {
        "request": request,
        "runtime_environment": dependencies.app_config.environment.name,
        "web_user_id": web_user_id(request),
        "active_profile": profile,
        "selected_profile_id": selected_target_id,
        "selected_target_id": selected_target_id,
        "profiles": profiles,
        "study_target_options": study_target_options(profiles),
        "language_defaults": dependencies.target_defaults.by_language_pack_id,
        "web_profile_form_defaults": form_defaults,
        "web_profile_form_language_pack_id": form_defaults.language_pack_id,
        "web_registration_form_display_name": f"Registered {form_defaults.display_name}",
        "translation_language_options": translation_language_options(
            profiles,
            dependencies.target_defaults,
        ),
        "anki_runtimes": (
            [runtime for runtime in runtime_inventory if runtime.enabled]
            if runtime_inventory is not None
            else dependencies.runtimes.list_runtimes()
        ),
        "web_acting_user": acting_user_context(
            request,
            dependencies,
            profile_inventory=inventory,
        ),
        "web_csrf_token": csrf_token(request),
        "message": "",
        "error": "",
        **context_extra,
    }


def admin_page_context(
    request: Request,
    dependencies: WebRequestDependencies,
    *,
    profile_inventory: Sequence[StudyProfile] | None = None,
    runtime_inventory: Sequence[AnkiRuntime] | None = None,
    **extra: object,
) -> dict[str, object]:
    """Build an admin context that does not require an acting user."""

    if selected_web_user_id(request) is not None:
        return page_context(
            request,
            dependencies,
            profile_inventory=profile_inventory,
            runtime_inventory=runtime_inventory,
            **extra,
        )
    return {
        "request": request,
        "runtime_environment": dependencies.app_config.environment.name,
        "web_user_id": None,
        "active_profile": None,
        "selected_profile_id": "",
        "selected_target_id": "",
        "profiles": [],
        "study_target_options": [],
        "translation_language_options": [],
        "anki_runtimes": (
            [runtime for runtime in runtime_inventory if runtime.enabled]
            if runtime_inventory is not None
            else dependencies.runtimes.list_runtimes()
        ),
        "web_acting_user": None,
        "web_csrf_token": csrf_token(request),
        "message": "",
        "error": "",
        **extra,
    }


def available_profiles(
    repository: StudyProfileRepository,
    user_id: int,
    config: BotConfig,
) -> list[StudyProfile]:
    return available_profiles_from_inventory(
        repository.list_profiles(),
        user_id,
        config,
    )


def available_profiles_from_inventory(
    profile_inventory: Sequence[StudyProfile],
    user_id: int,
    config: BotConfig,
) -> list[StudyProfile]:
    """Filter one caller-owned profile inventory for one visible user."""

    profiles = [
        profile
        for profile in profile_inventory
        if profile.owner_user_id is None or profile.owner_user_id == user_id
    ]
    if not any(profile.profile_id == DEFAULT_STUDY_PROFILE_ID for profile in profiles):
        profiles.insert(0, default_study_profile(config))
    return profiles


def profile_available_to_user(profile: StudyProfile, user_id: int) -> bool:
    return profile.owner_user_id is None or profile.owner_user_id == int(user_id)


def study_target_options(targets: Sequence[object]) -> list[dict[str, object]]:
    """Build complete, user-facing target choices for operational forms."""

    options: list[dict[str, object]] = []
    for target in targets:
        deck_name = str(getattr(target, "deck_name", "") or "").strip()
        display_name = str(getattr(target, "display_name", "") or "").strip()
        language_pack_id = str(getattr(target, "language_pack_id", "") or "").strip()
        model_name = str(getattr(target, "model_name", "") or "").strip()
        is_default = bool(getattr(target, "is_default", False))
        canonical_language = target_language(target)
        label_parts = [
            display_name or deck_name,
            language_label(canonical_language),
            deck_name,
            model_name,
        ]
        if is_default:
            label_parts.append("Default")
        options.append(
            {
                "value": str(getattr(target, "profile_id", "") or ""),
                "label": " | ".join(part for part in label_parts if part),
                "deck_name": deck_name,
                "language_pack_id": language_pack_id,
                "target_language": canonical_language,
                "model_name": model_name,
                "is_default": is_default,
            }
        )
    return options


def translation_language_options(
    targets: Sequence[object],
    target_defaults: StudyTargetDefaults,
) -> list[tuple[str, str]]:
    options: dict[str, str] = {
        defaults.target_language: defaults.display_name
        for defaults in target_defaults.by_language_pack_id.values()
    }
    for target in targets:
        code = target_language(target)
        options.setdefault(code, language_label(code))
    return sorted(options.items(), key=lambda item: item[1])


def language_label(language_code: str) -> str:
    return {"zh": "Chinese", "ja": "Japanese"}.get(language_code, language_code)


def target_language(target: object) -> str:
    try:
        return effective_profile_language(cast(StudyProfile, target))
    except (AttributeError, ValueError):
        if str(getattr(target, "language_pack_id", "") or "") == "japanese":
            return "ja"
        return "zh"


def acting_user_context(
    request: Request,
    dependencies: WebRequestDependencies,
    *,
    profile_inventory: Sequence[StudyProfile] | None = None,
) -> dict[str, object] | None:
    acting_user_id = selected_web_user_id(request)
    if acting_user_id is None:
        return None
    profiles = (
        available_profiles_from_inventory(
            profile_inventory,
            acting_user_id,
            dependencies.bot_config,
        )
        if profile_inventory is not None
        else available_profiles(
            dependencies.profiles,
            acting_user_id,
            dependencies.bot_config,
        )
    )
    app_user_id = selected_web_app_user_id(request)
    app_user = (
        dependencies.identities.user_by_id(app_user_id)
        if app_user_id is not None
        else None
    )
    return {
        "user_id": acting_user_id,
        "display_name": (
            app_user.display_name
            if app_user is not None
            else user_display_name(acting_user_id, profiles)
        ),
        "session_label": web_session_id(request, dependencies.web_config)[:8],
    }


def user_display_name(user_id: int, profiles: list[StudyProfile]) -> str:
    owned = [
        profile.display_name for profile in profiles if profile.owner_user_id == user_id
    ]
    return owned[0] if owned else f"Web User {user_id}"
