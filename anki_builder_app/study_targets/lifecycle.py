"""Provision and manage user-owned study targets."""

from __future__ import annotations

import re
from dataclasses import dataclass

from anki_builder_app.anki_runtime import (
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiProfileLoadMode,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_profiles.projection import profile_from_target
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AppUser,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)

from .defaults import StudyTargetDefaults
from .models import StudyTarget
from .ports import StudyTargetRuntimeCleanup
from .provisioning import StudyTargetProvisioner

_TARGET_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")


@dataclass(frozen=True, slots=True)
class DeletedStudyTarget:
    """Result of removing app-owned target metadata."""

    profile: StudyProfile
    selected_profile: StudyProfile | None


@dataclass(frozen=True, slots=True)
class StudyTargetLifecycleService:
    """Coordinate physical Anki resources and canonical target metadata."""

    identities: UserIdentityRepository
    accounts: AnkiAccountRepository
    profiles: StudyProfileRepository
    unit_of_work: CanonicalUnitOfWorkFactory
    gateway: AnkiGatewayClientFactory
    provisioner: StudyTargetProvisioner
    audit_logger: AuditEventSink
    runtime_cleanup: StudyTargetRuntimeCleanup
    target_defaults: StudyTargetDefaults

    def create_owned_target(
        self,
        *,
        discord_user_id: int,
        display_name: str,
        language_pack_id: str,
        deck_name: str = "",
        lookup_deck_name: str = "",
        model_name: str = "",
        target_id: str = "",
        requested_runtime_id: str = "",
        guild_id: int | None = None,
        channel_id: int | None = None,
    ) -> StudyProfile:
        """Create, provision, and select a new user-owned target."""

        return self._save_owned_target(
            discord_user_id=discord_user_id,
            display_name=display_name,
            language_pack_id=language_pack_id,
            deck_name=deck_name,
            lookup_deck_name=lookup_deck_name,
            model_name=model_name,
            target_id=target_id,
            requested_runtime_id=requested_runtime_id,
            allow_update=False,
            guild_id=guild_id,
            channel_id=channel_id,
        )

    def save_owned_target(
        self,
        *,
        discord_user_id: int,
        display_name: str,
        language_pack_id: str,
        deck_name: str = "",
        lookup_deck_name: str = "",
        model_name: str = "",
        target_id: str,
        requested_runtime_id: str = "",
        guild_id: int | None = None,
        channel_id: int | None = None,
    ) -> StudyProfile:
        """Provision and save a user-owned target, allowing an owned update."""

        return self._save_owned_target(
            discord_user_id=discord_user_id,
            display_name=display_name,
            language_pack_id=language_pack_id,
            deck_name=deck_name,
            lookup_deck_name=lookup_deck_name,
            model_name=model_name,
            target_id=target_id,
            requested_runtime_id=requested_runtime_id,
            allow_update=True,
            guild_id=guild_id,
            channel_id=channel_id,
        )

    def delete_owned_target(
        self,
        *,
        discord_user_id: int,
        target_id: str,
        guild_id: int | None = None,
        channel_id: int | None = None,
    ) -> DeletedStudyTarget:
        """Delete target metadata while retaining the Anki deck and cards."""

        operation_id = new_operation_id()
        try:
            return self._delete_target(
                operation_id=operation_id,
                actor_discord_user_id=discord_user_id,
                owner_discord_user_id=discord_user_id,
                target_id=target_id,
                event_type="study_target.deleted",
                guild_id=guild_id,
                channel_id=channel_id,
                operator_session="",
            )
        except Exception as exc:
            self._audit_failure(
                operation_id=operation_id,
                event_type="study_target.delete_failed",
                profile_id=target_id.strip(),
                actor_discord_user_id=discord_user_id,
                subject_discord_user_id=discord_user_id,
                guild_id=guild_id,
                channel_id=channel_id,
                operator_session="",
                error=exc,
            )
            raise

    def delete_target_as_admin(
        self,
        *,
        administrator_discord_user_id: int | None,
        operator_session: str,
        owner_discord_user_id: int,
        target_id: str,
    ) -> DeletedStudyTarget:
        """Delete another user's target metadata from the trusted admin surface."""

        operation_id = new_operation_id()
        try:
            return self._delete_target(
                operation_id=operation_id,
                actor_discord_user_id=administrator_discord_user_id,
                owner_discord_user_id=owner_discord_user_id,
                target_id=target_id,
                event_type="study_target.deleted_by_admin",
                guild_id=None,
                channel_id=None,
                operator_session=operator_session,
            )
        except Exception as exc:
            self._audit_failure(
                operation_id=operation_id,
                event_type="study_target.admin_delete_failed",
                profile_id=target_id.strip(),
                actor_discord_user_id=administrator_discord_user_id,
                subject_discord_user_id=owner_discord_user_id,
                guild_id=None,
                channel_id=None,
                operator_session=operator_session,
                error=exc,
            )
            raise

    def _delete_target(
        self,
        *,
        operation_id: str,
        actor_discord_user_id: int | None,
        owner_discord_user_id: int,
        target_id: str,
        event_type: str,
        guild_id: int | None,
        channel_id: int | None,
        operator_session: str,
    ) -> DeletedStudyTarget:
        cleaned_target_id = target_id.strip()
        with self.unit_of_work.open() as unit_of_work:
            app_user = self._app_user(
                owner_discord_user_id,
                identities=unit_of_work.identities,
            )
            target = unit_of_work.targets.target_by_id(cleaned_target_id)
            if target is None:
                raise LookupError(
                    f"study target not found: {cleaned_target_id}"
                )
            if target.app_user_id != app_user.id:
                raise PermissionError(
                    f"study target not owned by user: {cleaned_target_id}"
                )
            self._require_mutable_account_binding(
                unit_of_work,
                app_user_id=app_user.id,
                expected_account_id=target.anki_account_id,
            )

            profile = profile_from_target(
                target,
                identities=unit_of_work.identities,
                accounts=unit_of_work.accounts,
            )
            selected_target = unit_of_work.targets.selected_target(app_user.id)
            replacement_target = selected_target
            selected_target_is_deleted = (
                selected_target is not None
                and selected_target.target_id == cleaned_target_id
            )
            if selected_target_is_deleted:
                replacement_target = _replacement_target(
                    unit_of_work.targets.targets_for_user(app_user.id),
                    deleted_target=target,
                )
            replacement = (
                profile_from_target(
                    replacement_target,
                    identities=unit_of_work.identities,
                    accounts=unit_of_work.accounts,
                )
                if replacement_target is not None
                else None
            )

            unit_of_work.targets.delete_targets((cleaned_target_id,))
            if replacement_target is not None and selected_target_is_deleted:
                unit_of_work.targets.select_target(
                    app_user.id,
                    replacement_target.target_id,
                )
            self._audit(
                unit_of_work.audit,
                event_type,
                operation_id=operation_id,
                profile_id=cleaned_target_id,
                actor_discord_user_id=actor_discord_user_id,
                subject_discord_user_id=owner_discord_user_id,
                guild_id=guild_id,
                channel_id=channel_id,
                operator_session=operator_session,
                details={
                    "deck_name": profile.deck_name,
                    "anki_deck_retained": True,
                    "owner_discord_user_id": int(owner_discord_user_id),
                    **(
                        {"actor_discord_user_id": int(actor_discord_user_id)}
                        if actor_discord_user_id is not None
                        else {}
                    ),
                    **(
                        {"operator_session": operator_session}
                        if operator_session
                        else {}
                    ),
                    "selected_profile_id": (
                        replacement.profile_id
                        if replacement is not None
                        else None
                    ),
                },
            )
        self.runtime_cleanup.remove_target(cleaned_target_id)
        return DeletedStudyTarget(
            profile=profile,
            selected_profile=replacement,
        )

    def owned_targets(self, discord_user_id: int) -> tuple[StudyProfile, ...]:
        """Return enabled targets owned by one Discord user."""

        app_user = self._app_user(
            discord_user_id,
            identities=self.identities,
        )
        return tuple(self.profiles.profiles_for_app_user(app_user.id))

    def _save_owned_target(
        self,
        *,
        discord_user_id: int,
        display_name: str,
        language_pack_id: str,
        deck_name: str,
        lookup_deck_name: str,
        model_name: str,
        target_id: str,
        requested_runtime_id: str,
        allow_update: bool,
        guild_id: int | None,
        channel_id: int | None,
    ) -> StudyProfile:
        defaults = self.target_defaults.for_language(language_pack_id)
        app_user = self._app_user(
            discord_user_id,
            identities=self.identities,
        )
        account = self.accounts.account_for_user(app_user.id)
        if account is None or account.registration_status != "registered":
            raise PermissionError(
                "Complete Anki setup before creating a study target."
            )
        cleaned_runtime_id = requested_runtime_id.strip()
        if (
            cleaned_runtime_id
            and cleaned_runtime_id != account.anki_runtime_id
        ):
            raise PermissionError(
                "Study targets must use the runtime assigned to your Anki account."
            )

        resolved_display_name = display_name.strip() or defaults.display_name
        resolved_deck_name = deck_name.strip() or defaults.deck_name
        resolved_target_id = _target_id(
            target_id,
            discord_user_id=discord_user_id,
            display_name=resolved_display_name,
            deck_name=resolved_deck_name,
        )
        existing = self.profiles.profile_by_id(resolved_target_id)
        if existing is not None:
            if existing.owner_user_id != int(discord_user_id):
                raise PermissionError(
                    f"study target not owned by user: {resolved_target_id}"
                )
            if not allow_update:
                raise ValueError(
                    f"study target already exists: {resolved_target_id}"
                )

        profile = StudyProfile(
            profile_id=resolved_target_id,
            display_name=resolved_display_name,
            anki_runtime_id=account.anki_runtime_id,
            deck_name=resolved_deck_name,
            model_name=model_name.strip() or defaults.model_name,
            lookup_deck_name=lookup_deck_name.strip(),
            source_language=defaults.source_language,
            target_language=defaults.target_language,
            language_pack_id=defaults.language_pack_id,
            card_template_id=defaults.card_template_id,
            owner_user_id=int(discord_user_id),
            example_difficulty=(
                existing.example_difficulty if existing is not None
                else "beginner" if defaults.language_pack_id == "chinese" else "advanced"
            ),
        )
        operation_id = new_operation_id()
        try:
            with self.gateway.open_session(
                AnkiOperationContext(
                    operation_id=operation_id,
                    operation_name="study_target_provision",
                    runtime_id=account.anki_runtime_id,
                    profile_name=account.anki_profile_name,
                    account_id=account.account_id,
                    app_user_id=app_user.id,
                    actor_user_id=int(discord_user_id),
                    profile_id=None,
                    profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
                    profile_sync_state=account.required_sync_state(),
                )
            ) as client:
                self.provisioner.ensure_ready(client, profile)
                # Keep the physical lane until metadata commits. Otherwise a
                # full recovery can erase provisioning and republish the same
                # registered account before this final fence observes it.
                with self.unit_of_work.open() as unit_of_work:
                    transaction_existing = unit_of_work.targets.target_by_id(
                        profile.profile_id
                    )
                    first_enabled_target = not unit_of_work.targets.targets_for_user(
                        app_user.id
                    ) and (
                        transaction_existing is None
                        or not transaction_existing.enabled
                    )
                    self._require_mutable_account_binding(
                        unit_of_work,
                        app_user_id=app_user.id,
                        expected_account_id=account.account_id,
                        expected_runtime_id=account.anki_runtime_id,
                        expected_profile_name=account.anki_profile_name,
                        expected_registration_payload_json=(
                            account.registration_payload_json
                        ),
                        allow_unfinished_sync=first_enabled_target,
                    )
                    if transaction_existing is not None:
                        if transaction_existing.app_user_id != app_user.id:
                            raise PermissionError(
                                "study target not owned by user: "
                                f"{profile.profile_id}"
                            )
                        if not allow_update and existing is None:
                            raise ValueError(
                                "study target already exists: "
                                f"{profile.profile_id}"
                            )
                    unit_of_work.targets.upsert_target(
                        _owned_target(
                            profile,
                            app_user_id=app_user.id,
                            account_id=account.account_id,
                        )
                    )
                    unit_of_work.targets.select_target(
                        app_user.id,
                        profile.profile_id,
                    )
                    self._audit(
                        unit_of_work.audit,
                        (
                            "study_target.saved"
                            if allow_update
                            else "study_target.created"
                        ),
                        operation_id=operation_id,
                        profile_id=profile.profile_id,
                        actor_discord_user_id=discord_user_id,
                        subject_discord_user_id=discord_user_id,
                        guild_id=guild_id,
                        channel_id=channel_id,
                        operator_session="",
                        details={
                            "deck_name": profile.deck_name,
                            "lookup_deck_name": (
                                profile.resolved_lookup_deck_name
                            ),
                            "model_name": profile.model_name,
                            "language_pack_id": profile.language_pack_id,
                            "updated_existing": existing is not None,
                            "anki_resources_provisioned": True,
                        },
                    )
        except Exception as exc:
            self._audit_failure(
                operation_id=operation_id,
                event_type=(
                    "study_target.save_failed"
                    if allow_update
                    else "study_target.create_failed"
                ),
                profile_id=profile.profile_id,
                actor_discord_user_id=discord_user_id,
                subject_discord_user_id=discord_user_id,
                guild_id=guild_id,
                channel_id=channel_id,
                operator_session="",
                error=exc,
            )
            raise

        stored_profile = self.profiles.profile_by_id(profile.profile_id)
        if stored_profile is None:
            raise RuntimeError(
                f"study target was not persisted: {profile.profile_id}"
            )
        return stored_profile

    @staticmethod
    def _require_mutable_account_binding(
        unit_of_work: CanonicalUnitOfWork,
        *,
        app_user_id: int,
        expected_account_id: str,
        expected_runtime_id: str = "",
        expected_profile_name: str = "",
        expected_registration_payload_json: str | None = None,
        allow_unfinished_sync: bool = False,
    ) -> None:
        """Revalidate the account and every sync fence before target metadata."""

        account = unit_of_work.accounts.account_for_user(app_user_id)
        if (
            account is None
            or account.account_id != expected_account_id
            or account.app_user_id != app_user_id
            or (
                expected_runtime_id
                and account.anki_runtime_id != expected_runtime_id
            )
            or (
                expected_profile_name
                and account.anki_profile_name != expected_profile_name
            )
            or (
                expected_registration_payload_json is not None
                and account.registration_payload_json
                != expected_registration_payload_json
            )
            or account.registration_status != "registered"
        ):
            raise PermissionError(
                "The registered Anki account changed before the study target "
                "metadata could be updated."
            )
        if unit_of_work.sync_queue.has_active_lease(app_user_id):
            raise ValueError(
                "Study targets cannot change while Anki synchronization is active."
            )
        if unit_of_work.mutation_outcomes.has_unresolved_for_user(app_user_id):
            raise ValueError(
                "Study targets cannot change while an Anki mutation is unresolved."
            )
        if unit_of_work.sync_queue.has_unfinished_mutation_recovery(app_user_id):
            raise ValueError(
                "Study targets cannot change while Anki mutation recovery is pending."
            )
        if (
            not allow_unfinished_sync
            and unit_of_work.sync_queue.has_unfinished_sync(app_user_id)
        ):
            raise ValueError(
                "Study targets cannot change while Anki synchronization is pending."
            )

    def _app_user(
        self,
        discord_user_id: int,
        *,
        identities: UserIdentityRepository,
    ) -> AppUser:
        app_user = identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(discord_user_id)),
        )
        if app_user is None:
            raise LookupError("Complete Anki setup before managing study targets.")
        return app_user

    def _audit(
        self,
        audit_logger: AuditEventSink,
        event_type: str,
        *,
        operation_id: str,
        profile_id: str,
        actor_discord_user_id: int | None,
        subject_discord_user_id: int,
        guild_id: int | None,
        channel_id: int | None,
        operator_session: str,
        details: dict[str, object],
    ) -> None:
        audit_logger.record(
            event_type,
            context=AuditContext(
                operation_id=operation_id,
                profile_id=profile_id,
                actor_user_id=actor_discord_user_id,
                subject_user_id=int(subject_discord_user_id),
                guild_id=guild_id,
                channel_id=channel_id,
            ),
            details={
                **details,
                **(
                    {"operator_session": operator_session}
                    if operator_session
                    else {}
                ),
            },
        )

    def _audit_failure(
        self,
        *,
        operation_id: str,
        event_type: str,
        profile_id: str,
        actor_discord_user_id: int | None,
        subject_discord_user_id: int,
        guild_id: int | None,
        channel_id: int | None,
        operator_session: str,
        error: Exception,
    ) -> None:
        self.audit_logger.record(
            event_type,
            context=AuditContext(
                operation_id=operation_id,
                profile_id=profile_id,
                actor_user_id=actor_discord_user_id,
                subject_user_id=int(subject_discord_user_id),
                guild_id=guild_id,
                channel_id=channel_id,
            ),
            outcome="failed",
            details={
                "error_type": type(error).__name__,
                "error": str(error)[:1000],
                **(
                    {"operator_session": operator_session}
                    if operator_session
                    else {}
                ),
            },
        )


def _replacement_target(
    candidates: list[StudyTarget],
    *,
    deleted_target: StudyTarget,
) -> StudyTarget | None:
    remaining = [
        candidate
        for candidate in candidates
        if candidate.target_id != deleted_target.target_id
    ]
    same_language = [
        candidate
        for candidate in remaining
        if candidate.language_pack_id == deleted_target.language_pack_id
    ]
    if same_language:
        return same_language[0]
    return remaining[0] if remaining else None


def _owned_target(
    profile: StudyProfile,
    *,
    app_user_id: int,
    account_id: str,
) -> StudyTarget:
    return StudyTarget(
        target_id=profile.profile_id,
        app_user_id=app_user_id,
        anki_account_id=account_id,
        display_name=profile.display_name,
        source_language=profile.source_language,
        target_language=profile.target_language,
        language_pack_id=profile.language_pack_id,
        card_template_id=profile.card_template_id,
        deck_name=profile.deck_name,
        lookup_deck_name=profile.lookup_deck_name,
        model_name=profile.model_name,
        enabled=True,
        default_for_language=True,
        guild_id=profile.guild_id,
        channel_id=profile.channel_id,
        created_at="",
        updated_at="",
        example_difficulty=profile.example_difficulty,
    )


def _target_id(
    requested: str,
    *,
    discord_user_id: int,
    display_name: str,
    deck_name: str,
) -> str:
    cleaned = requested.strip()
    if not cleaned:
        slug = re.sub(
            r"[^a-z0-9_.-]+",
            "-",
            (display_name or deck_name).strip().casefold(),
        ).strip("-._")
        prefix = f"discord-{int(discord_user_id)}-"
        slug = (slug or "target")[: 100 - len(prefix)].rstrip("-._")
        cleaned = prefix + (slug or "target")
    if _TARGET_ID_PATTERN.fullmatch(cleaned) is None:
        raise ValueError(
            "target id must contain 1-100 letters, numbers, dots, "
            "underscores, or hyphens and must start with a letter or number."
        )
    return cleaned
