"""Profile ownership and workflow-scope resolution for web features."""

from __future__ import annotations

from fastapi import Request

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.content.translation import TranslationLanguageRegistry
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import DEFAULT_STUDY_PROFILE_ID, StudyProfile
from anki_builder_app.study_targets.defaults import (
    LanguageProfileDefaults,
    StudyTargetDefaults,
)

from .dependencies import WebRequestDependencies, WebWorkflowScope
from .page_context import available_profiles, profile_available_to_user
from .session import active_profile, request_context_for_web, web_user_id


def workflow_scope(
    request: Request,
    dependencies: WebRequestDependencies,
    profile_id: str | None = None,
    *,
    admission_wait_enabled: bool = False,
) -> WebWorkflowScope:
    config = dependencies.web_config
    context = request_context_for_web(request, profile_id=profile_id)
    resolved_profile_id = profile_id or active_profile(
        request,
        config,
        dependencies.profiles,
        default_study_profile(dependencies.bot_config),
    ).profile_id
    context = DiscordRequestContext(
        user_id=context.user_id,
        profile_id=resolved_profile_id,
        admission_wait_enabled=admission_wait_enabled,
    )
    return dependencies.application_container({DiscordRequestContext: context})


def resolve_target_profile(
    request: Request,
    dependencies: WebRequestDependencies,
    profile_id: str = "",
) -> StudyProfile:
    """Return an owned or shared study target for one web request."""

    user_id = web_user_id(request)
    repository = dependencies.profiles
    value = profile_id.strip()
    if not value:
        selected = repository.selected_profile_for_user(user_id)
        if selected is not None and profile_available_to_user(selected, user_id):
            return selected
        return repository.default_profile(default_study_profile(dependencies.bot_config))
    profile: StudyProfile | None
    if value == DEFAULT_STUDY_PROFILE_ID:
        profile = repository.profile_by_id(value) or repository.default_profile(
            default_study_profile(dependencies.bot_config)
        )
    else:
        profile = repository.profile_by_id(value)
    if profile is None:
        raise LookupError(f"study target not found: {value}")
    if not profile_available_to_user(profile, user_id):
        raise PermissionError(f"study target not available to user: {value}")
    return profile


def resolve_profile_for_language(
    request: Request,
    dependencies: WebRequestDependencies,
    language_code: str,
    selected_target_id: str = "",
) -> StudyProfile:
    """Resolve an owned target from a user-facing language choice."""

    language = dependencies.application_container.get(TranslationLanguageRegistry).study(language_code).info.code
    user_id = web_user_id(request)
    selected = selected_target_id.strip()
    if selected:
        profile = resolve_target_profile(request, dependencies, selected)
        if effective_profile_language(profile) == language:
            return profile

    targets = available_profiles(
        dependencies.profiles,
        user_id,
        dependencies.bot_config,
    )
    matching = [
        target
        for target in targets
        if effective_profile_language(target) == language
    ]
    if not matching:
        defaults = language_defaults_for_code(
            language,
            dependencies.target_defaults,
            dependencies.application_container.get(TranslationLanguageRegistry),
        )
        raise LookupError(
            f"Create the {defaults.display_name} study target before using "
            f"{language}."
        )

    active = active_profile(
        request,
        dependencies.web_config,
        dependencies.profiles,
        default_study_profile(dependencies.bot_config),
    )
    if any(target.profile_id == active.profile_id for target in matching):
        return resolve_target_profile(request, dependencies, active.profile_id)

    default = next((target for target in matching if target.is_default), None)
    return resolve_target_profile(
        request,
        dependencies,
        (default or matching[0]).profile_id,
    )


def resolve_translation_profile(
    request: Request,
    dependencies: WebRequestDependencies,
    study_target: str,
    card_language_code: str,
) -> StudyProfile:
    if study_target.strip():
        return resolve_target_profile(request, dependencies, study_target)
    if card_language_code.strip():
        return resolve_profile_for_language(
            request,
            dependencies,
            card_language_code,
        )
    return resolve_target_profile(request, dependencies)


def language_defaults_for_code(
    language_code: str,
    target_defaults: StudyTargetDefaults,
    languages: TranslationLanguageRegistry,
) -> LanguageProfileDefaults:
    language = languages.study(language_code).info.code
    for defaults in target_defaults.by_language_pack_id.values():
        if defaults.target_language == language:
            return defaults
    raise LookupError(f"no study target is available for {language}")
