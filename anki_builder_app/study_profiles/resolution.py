"""Application service for resolving active study profiles."""

from __future__ import annotations

from collections.abc import Iterable

from .models import DEFAULT_STUDY_PROFILE_ID, StudyProfile, StudyProfileContext
from .ports import StudyProfileRepository


class StudyProfileResolver:
    """Resolve a request context into the active study profile."""

    def __init__(
        self,
        repository: StudyProfileRepository,
        fallback_profile: StudyProfile,
    ) -> None:
        self.repository = repository
        self.fallback_profile = fallback_profile

    def resolve(self, context: StudyProfileContext | None = None) -> StudyProfile:
        """Return the explicit, scoped, or default study profile for a request."""

        resolved_context = context or StudyProfileContext()
        if resolved_context.profile_id:
            if resolved_context.profile_id == DEFAULT_STUDY_PROFILE_ID:
                profile = self.repository.profile_by_id(resolved_context.profile_id)
                if profile is None:
                    profile = self.fallback_profile
            else:
                profile = self.repository.profile_by_id(resolved_context.profile_id)
            if profile is None:
                raise LookupError(
                    f"study profile not found: {resolved_context.profile_id}"
                )
            if not can_use_profile(profile, resolved_context):
                raise PermissionError(
                    "study profile not available in this context: "
                    f"{resolved_context.profile_id}"
                )
            return profile
        if resolved_context.user_id is not None:
            selected = self.repository.selected_profile_for_user(
                resolved_context.user_id
            )
            if selected is not None and can_use_profile(selected, resolved_context):
                return selected
        scoped = best_scoped_profile(
            self.repository.list_profiles(),
            resolved_context,
        )
        if scoped is not None:
            return scoped
        return self.repository.default_profile(self.fallback_profile)


def best_scoped_profile(
    profiles: Iterable[StudyProfile],
    context: StudyProfileContext,
) -> StudyProfile | None:
    """Return the most specific profile matching one request context."""

    candidates = [
        profile
        for profile in profiles
        if _profile_matches_context(profile, context)
    ]
    if not candidates:
        return None
    return sorted(candidates, key=_profile_specificity, reverse=True)[0]


def can_use_profile(profile: StudyProfile, context: StudyProfileContext) -> bool:
    """Return whether a request context may use a profile."""

    scopes = (profile.owner_user_id, profile.guild_id, profile.channel_id)
    if profile.is_default and all(scope is None for scope in scopes):
        return True
    return (
        _scope_matches(profile.owner_user_id, context.user_id)
        and _scope_matches(profile.guild_id, context.guild_id)
        and _scope_matches(profile.channel_id, context.channel_id)
    )


def _scope_matches(profile_value: int | None, context_value: int | None) -> bool:
    return profile_value is None or profile_value == context_value


def _profile_matches_context(
    profile: StudyProfile,
    context: StudyProfileContext,
) -> bool:
    scoped_values = (profile.owner_user_id, profile.guild_id, profile.channel_id)
    if all(value is None for value in scoped_values):
        return False
    return (
        _scope_matches(profile.owner_user_id, context.user_id)
        and _scope_matches(profile.guild_id, context.guild_id)
        and _scope_matches(profile.channel_id, context.channel_id)
    )


def _profile_specificity(profile: StudyProfile) -> tuple[int, int, int, str]:
    return (
        1 if profile.channel_id is not None else 0,
        1 if profile.guild_id is not None else 0,
        1 if profile.owner_user_id is not None else 0,
        profile.profile_id,
    )
