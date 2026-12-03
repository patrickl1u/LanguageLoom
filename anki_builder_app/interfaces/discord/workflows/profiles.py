"""Study profile workflows for Discord commands."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.content.translation import TranslationLanguageRegistry
from anki_builder_app.composition.context import DiscordRequestContext
from anki_builder_app.study_profiles.defaults import default_study_profile
from anki_builder_app.study_profiles.language import effective_profile_language
from anki_builder_app.study_profiles.models import (
    DEFAULT_STUDY_PROFILE_ID,
    StudyProfile,
    StudyProfileContext,
)
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.resolution import best_scoped_profile, can_use_profile
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository


class MissingTranslationProfileError(LookupError):
    """A translation has no accessible personal target in its card language."""


@dataclass(frozen=True)
class StudyProfileSuggestion:
    """One selectable study profile option for Discord autocomplete."""

    label: str
    profile_id: str


@dataclass(frozen=True)
class StudyProfileWorkflow:
    """Read and update active study profile selections."""

    repository: StudyProfileRepository
    context: DiscordRequestContext
    config: BotConfig
    active_profile: StudyProfile
    audit_logger: AuditEventSink
    identities: UserIdentityRepository
    accounts: AnkiAccountRepository

    def show_active(self) -> str:
        """Return details for the active study profile."""

        return "Active study profile:\n" + _format_profile(self.active_profile)

    def list_profiles(self) -> str:
        """Return available study profiles."""

        profiles = self._available_profiles()
        if not profiles:
            return "No study profiles are configured."
        personal = [
            profile
            for profile in profiles
            if self.context.user_id is not None
            and profile.owner_user_id == self.context.user_id
        ]
        shared_defaults = [
            profile
            for profile in profiles
            if profile not in personal and profile.is_default
        ]
        other_shared = [
            profile
            for profile in profiles
            if profile not in personal and profile not in shared_defaults
        ]

        lines = ["Study profiles:", "Your personal targets:"]
        if personal:
            lines.extend(self._format_profile_summaries(personal))
        else:
            lines.append(f"- {self._missing_personal_target_message()}")

        lines.append("Shared defaults:")
        if shared_defaults:
            lines.extend(self._format_profile_summaries(shared_defaults))
        else:
            lines.append("- None configured.")

        if other_shared:
            lines.append("Other shared targets available here:")
            lines.extend(self._format_profile_summaries(other_shared))
        return "\n".join(lines)

    def autocomplete_profiles(self, current: str = "", *, limit: int = 25) -> list[StudyProfileSuggestion]:
        """Return available study profiles for Discord autocomplete."""

        query = current.casefold().strip()
        suggestions: list[StudyProfileSuggestion] = []
        for profile in self._available_profiles():
            if query and query not in _profile_search_text(profile):
                continue
            suggestions.append(
                StudyProfileSuggestion(
                    label=_format_profile_choice(profile, active_profile_id=self.active_profile.profile_id),
                    profile_id=profile.profile_id,
                )
            )
            if len(suggestions) >= max(1, limit):
                break
        return suggestions

    def select_profile(self, profile_id: str) -> str:
        """Persist a user's active study profile selection."""

        if self.context.user_id is None:
            raise ValueError("Cannot select a profile without a Discord user id.")
        profile = self._profile_for_selection(profile_id.strip())
        self._ensure_profile_available(profile)
        self.repository.select_profile_for_user(self.context.user_id, profile.profile_id)
        self._audit(
            "study_profile.selected",
            {
                "selected_profile_id": profile.profile_id,
                "previous_profile_id": self.active_profile.profile_id,
                "profile_materialized": False,
            },
            profile_id=profile.profile_id,
        )
        return "Selected study profile:\n" + _format_profile(profile)

    def set_example_difficulty(self, difficulty: str) -> str:
        """Set the active, user-owned Chinese profile's future example ordering."""

        if self.context.user_id is None:
            raise PermissionError("Sign in before changing example difficulty.")
        updated = self.repository.set_example_difficulty_for_user(
            self.context.user_id, self.active_profile.profile_id, difficulty
        )
        self._audit(
            "study_profile.example_difficulty_changed",
            {"example_difficulty": updated.example_difficulty},
            profile_id=updated.profile_id,
        )
        return (
            f"Examples for {updated.display_name}: {updated.example_difficulty.title()}. "
            "This affects future example lookups, including those started from an open preview. "
            "Saved cards and examples already shown are unchanged."
        )

    def diagnose(self, target: str, *, languages: TranslationLanguageRegistry) -> str:
        """Return diagnostic details for active or language-targeted profile routing."""

        normalized_target = target.strip().casefold()
        if normalized_target == "active":
            profile = self.active_profile
            route_label = "active request profile"
        elif normalized_target in {"zh", "ja", "chinese", "japanese"}:
            language_code = languages.study(normalized_target).info.code
            profile = self.profile_for_card_language(language_code, languages=languages)
            route_label = f"{language_code} translation Add-to-Anki profile"
        else:
            raise ValueError("diagnose target must be active, zh, or ja.")

        selected = (
            self.repository.selected_profile_for_user(self.context.user_id)
            if self.context.user_id
            else None
        )
        selected_id = selected.profile_id if selected is not None else "<none>"
        lines = [
            "Study profile diagnosis:",
            f"Route: {route_label}",
            f"Request user: {_format_optional_id(self.context.user_id)}",
            f"Request guild: {_format_optional_id(self.context.guild_id)}",
            f"Request channel: {_format_optional_id(self.context.channel_id)}",
            f"Dry run: {str(self.config.anki_dry_run).lower()}",
            f"Selected profile: `{selected_id}`",
            _format_profile(profile),
            f"Anki runtime: {profile.anki_runtime_id}",
        ]
        return "\n".join(lines)

    def profile_for_card_language(self, card_language_code: str, *, languages: TranslationLanguageRegistry) -> StudyProfile:
        """Return the profile that should receive a translated card language."""

        language_code = languages.study(card_language_code).info.code
        profile_context = self._profile_context()
        candidates: list[StudyProfile] = []

        if self.context.profile_id:
            explicit = self.repository.profile_by_id(self.context.profile_id)
            if explicit is not None:
                candidates.append(explicit)
        if self.context.user_id is not None:
            selected = self.repository.selected_profile_for_user(self.context.user_id)
            if selected is not None:
                candidates.append(selected)
        scoped = best_scoped_profile(self.repository.list_profiles(), profile_context)
        if scoped is not None:
            candidates.append(scoped)
        candidates.extend(self.repository.list_profiles())
        if language_code == "zh":
            candidates.append(self.repository.default_profile(default_study_profile(self.config)))

        seen: set[str] = set()
        for profile in candidates:
            if profile.profile_id in seen:
                continue
            seen.add(profile.profile_id)
            if (
                self.context.user_id is not None
                and profile.owner_user_id != self.context.user_id
            ):
                continue
            if _profile_matches_language(profile, language_code) and can_use_profile(
                profile,
                profile_context,
            ):
                return profile

        label = languages.study(language_code).info.name
        raise MissingTranslationProfileError(
            f"No {label} study profile is available for this translation. "
            "Use /profile list and /profile select to choose a matching profile, "
            "or /setup to connect a deck for that language, then press Add to Anki again."
        )

    def _available_profiles(self) -> list[StudyProfile]:
        profiles = self.repository.list_profiles()
        if not any(profile.profile_id == DEFAULT_STUDY_PROFILE_ID for profile in profiles):
            profiles = [default_study_profile(self.config), *profiles]
        return [
            profile
            for profile in profiles
            if can_use_profile(profile, self._profile_context())
        ]

    def _format_profile_summaries(
        self,
        profiles: list[StudyProfile],
    ) -> list[str]:
        return [
            (
                "*" if profile.profile_id == self.active_profile.profile_id else "-"
            )
            + f" {_format_profile_summary(profile)}"
            for profile in profiles
        ]

    def _missing_personal_target_message(self) -> str:
        user_id = self.context.user_id
        if user_id is None:
            return "Personal targets require a Discord user."
        app_user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(user_id)),
        )
        if app_user is None:
            return "Anki is not connected. Run `/setup` to get started."
        if app_user.status != "active":
            return (
                "Your Anki Builder account is not active. "
                "Contact an administrator."
            )

        account = self.accounts.account_for_user(app_user.id)
        if account is None:
            return "No personal Anki account exists. Run `/setup` to continue."
        return _missing_target_account_message(account)

    def _profile_for_selection(self, profile_id: str) -> StudyProfile:
        if not profile_id:
            raise ValueError("Profile id is required.")
        profile = self.repository.profile_by_id(profile_id)
        if profile is not None:
            return profile
        if profile_id == DEFAULT_STUDY_PROFILE_ID:
            raise LookupError(
                "Create the configured Chinese study target before selecting it."
            )
        raise LookupError(f"study profile not found: {profile_id}")

    def _ensure_profile_available(self, profile: StudyProfile) -> None:
        if not can_use_profile(profile, self._profile_context()):
            raise PermissionError(f"study profile not available in this context: {profile.profile_id}")

    def _profile_context(self) -> StudyProfileContext:
        return self.context.to_profile_context()

    def _audit(
        self,
        event_type: str,
        details: dict[str, object],
        *,
        profile_id: str | None = None,
    ) -> None:
        self.audit_logger.record(
            event_type,
            context=AuditContext(
                operation_id=new_operation_id(),
                profile_id=profile_id or self.active_profile.profile_id,
                actor_user_id=self.context.user_id,
                subject_user_id=self.context.user_id,
                guild_id=self.context.guild_id,
                channel_id=self.context.channel_id,
            ),
            details=details,
        )


def _format_profile(profile: StudyProfile) -> str:
    scope = _format_scope(profile)
    return (
        f"Name: {profile.display_name}\n"
        f"ID: `{profile.profile_id}`\n"
        f"Write deck: {profile.deck_name}\n"
        f"Lookup deck: {profile.resolved_lookup_deck_name}\n"
        f"Model: {profile.model_name}\n"
        f"Languages: {profile.source_language} -> {profile.target_language}\n"
        f"Language pack: {profile.language_pack_id}\n"
        f"Card template: {profile.card_template_id}\n"
        f"{_example_difficulty_line(profile)}"
        f"Scope: {scope}"
    )


def _example_difficulty_line(profile: StudyProfile) -> str:
    if profile.language_pack_id != "chinese":
        return ""
    return f"Example difficulty: {profile.example_difficulty.title()}\n"


def _format_profile_summary(profile: StudyProfile) -> str:
    return (
        f"`{profile.profile_id}` - {profile.display_name} "
        f"[{profile.source_language}->{profile.target_language}] "
        f"write_deck=`{profile.deck_name}` "
        f"lookup_deck=`{profile.resolved_lookup_deck_name}` "
        f"model=`{profile.model_name}`"
    )


def _format_profile_choice(profile: StudyProfile, *, active_profile_id: str) -> str:
    marker = "*" if profile.profile_id == active_profile_id else "-"
    language = effective_profile_language(profile)
    label = (
        f"{marker} {profile.display_name} [{language}] "
        f"deck={profile.deck_name} id={profile.profile_id}"
    )
    return label[:100]


def _missing_target_account_message(account: AnkiAccount) -> str:
    if account.sync_status in {"failed", "blocked"}:
        return (
            "Your Anki setup did not finish syncing. Run `/setup` to check it; "
            "contact an administrator if it still fails."
        )
    if account.registration_status == "syncing" or account.sync_status == "pending":
        return (
            "Your Anki collection is still syncing. Run `/setup` to check its "
            "status, then try again when setup finishes."
        )
    if account.registration_status == "maintenance":
        return (
            "Your Anki account is under maintenance. Try again later or contact "
            "an administrator."
        )
    if account.registration_status != "registered":
        return "Your Anki setup is incomplete. Run `/setup` to continue."
    return (
        "Anki is connected, but no personal study target is configured. Run "
        "`/setup` to continue; contact an administrator if setup says it is ready."
    )


def _profile_search_text(profile: StudyProfile) -> str:
    return " ".join(
        (
            profile.profile_id,
            profile.display_name,
            profile.deck_name,
            profile.resolved_lookup_deck_name,
            profile.model_name,
            profile.source_language,
            profile.target_language,
            profile.language_pack_id,
            effective_profile_language(profile),
        )
    ).casefold()


def _profile_matches_language(profile: StudyProfile, language_code: str) -> bool:
    return effective_profile_language(profile) == language_code


def _format_optional_id(value: int | None) -> str:
    return str(value) if value is not None else "<none>"


def _format_scope(profile: StudyProfile) -> str:
    parts: list[str] = []
    if profile.owner_user_id is not None:
        parts.append(f"user:{profile.owner_user_id}")
    if profile.guild_id is not None:
        parts.append(f"guild:{profile.guild_id}")
    if profile.channel_id is not None:
        parts.append(f"channel:{profile.channel_id}")
    if profile.is_default:
        parts.append("default")
    return ", ".join(parts) if parts else "global"
