"""Canonical persistence adapter for study profiles."""

from __future__ import annotations

from anki_builder_app.users.profile_names import (
    IDLE_ANKI_PROFILE_NAME,
    anki_profile_name_for_discord_user,
)
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)
from anki_builder_app.persistence.unit_of_work import CanonicalUnitOfWorkFactory

from .lifecycle import require_profile_metadata_write_ready
from .models import StudyProfile
from .projection import (
    profile_from_app_user_target,
    profile_from_target,
    profiles_from_inventory,
)


class CanonicalStudyProfileRepository:
    """Construct runtime study profiles from canonical accounts and targets."""

    def __init__(
        self,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        targets: StudyTargetRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
    ) -> None:
        self._identities = identities
        self._accounts = accounts
        self._targets = targets
        self._unit_of_work = unit_of_work

    def upsert_profile(self, profile: StudyProfile) -> None:
        """Insert or update a study profile."""

        with self._unit_of_work.open() as work:
            existing_target = work.targets.target_by_id(profile.profile_id)
            if existing_target is not None:
                self._ensure_existing_target_owner(
                    existing_target,
                    profile,
                    identities=work.identities,
                )
                if not existing_target.enabled:
                    raise PermissionError(
                        "This study target is disabled. Create a new target ID "
                        "instead of reactivating old card-edit links."
                    )
            app_user_id: int | None = None
            if profile.owner_user_id is not None:
                user = work.identities.ensure_user_for_identity(
                    DISCORD_IDENTITY_PROVIDER,
                    str(int(profile.owner_user_id)),
                    profile.display_name
                    or f"Discord User {profile.owner_user_id}",
                )
                app_user_id = user.id
            account = self._account_for_profile(
                profile,
                app_user_id,
                accounts=work.accounts,
            )
            stored_account = work.accounts.upsert_account(account)
            default_for_language = profile.is_default
            if app_user_id is not None and not default_for_language:
                siblings = work.targets.targets_for_user(app_user_id)
                default_for_language = not any(
                    sibling.language_pack_id == profile.language_pack_id
                    and sibling.default_for_language
                    and sibling.target_id != profile.profile_id
                    for sibling in siblings
                )
                if (
                    existing_target is not None
                    and existing_target.default_for_language
                ):
                    default_for_language = True
            work.targets.upsert_target(
                StudyTarget(
                    target_id=profile.profile_id,
                    app_user_id=app_user_id,
                    anki_account_id=stored_account.account_id,
                    display_name=profile.display_name,
                    source_language=profile.source_language,
                    target_language=profile.target_language,
                    language_pack_id=profile.language_pack_id,
                    card_template_id=profile.card_template_id,
                    deck_name=profile.deck_name,
                    lookup_deck_name=profile.lookup_deck_name,
                    model_name=profile.model_name,
                    enabled=True,
                    default_for_language=default_for_language,
                    guild_id=profile.guild_id,
                    channel_id=profile.channel_id,
                    created_at=(
                        existing_target.created_at if existing_target else ""
                    ),
                    updated_at=(
                        existing_target.updated_at if existing_target else ""
                    ),
                    example_difficulty=profile.example_difficulty,
                )
            )

    def set_example_difficulty_for_user(
        self, user_id: int, profile_id: str, difficulty: str
    ) -> StudyProfile:
        if difficulty not in {"beginner", "advanced"}:
            raise ValueError("Unsupported example difficulty.")
        with self._unit_of_work.open() as work:
            profile = self._profile_by_id(
                profile_id, identities=work.identities,
                accounts=work.accounts, targets=work.targets,
            )
            if profile is None or profile.owner_user_id != int(user_id):
                raise PermissionError("Study profile is not owned by this user.")
            app_user = work.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER, str(int(user_id))
            )
            if app_user is None:
                raise LookupError("Study profile owner not found.")
            require_profile_metadata_write_ready(work.accounts, app_user.id)
            if profile.language_pack_id != "chinese":
                raise ValueError("Example difficulty is available for Chinese profiles only.")
            work.targets.set_example_difficulty(profile_id, difficulty)
        updated = self.profile_by_id(profile_id)
        if updated is None:
            raise LookupError("Study profile was removed.")
        return updated

    def _ensure_existing_target_owner(
        self,
        target: StudyTarget,
        profile: StudyProfile,
        *,
        identities: UserIdentityRepository,
    ) -> None:
        requested_owner = profile.owner_user_id
        if target.app_user_id is None:
            if requested_owner is None:
                return
            raise PermissionError(
                f"study target ownership cannot be changed: {profile.profile_id}"
            )
        identity = identities.identity_for_user(
            target.app_user_id,
            DISCORD_IDENTITY_PROVIDER,
        )
        if identity is None:
            raise PermissionError(
                f"study target owner identity is missing: {profile.profile_id}"
            )
        existing_owner = int(identity.provider_subject)
        if requested_owner != existing_owner:
            raise PermissionError(
                f"study target ownership cannot be changed: {profile.profile_id}"
            )

    def profile_by_id(self, profile_id: str) -> StudyProfile | None:
        """Return a usable profile by id, not a disabled retained target."""

        return self._profile_by_id(
            profile_id,
            identities=self._identities,
            accounts=self._accounts,
            targets=self._targets,
        )

    def list_profiles(self) -> list[StudyProfile]:
        """Return visible profiles without projecting orphaned owners as shared."""

        targets = self._targets.list_targets()
        owner_ids = {target.app_user_id for target in targets if target.app_user_id is not None}
        identities = [
            identity for owner_id in sorted(owner_ids)
            if (identity := self._identities.identity_for_user(owner_id, DISCORD_IDENTITY_PROVIDER)) is not None
        ]
        return profiles_from_inventory(
            targets,
            self._accounts.list_accounts(registered_only=False),
            identities,
        )

    def profiles_for_app_user(self, app_user_id: int) -> list[StudyProfile]:
        """Return profiles inside one exact canonical application-user scope."""

        return [
            profile_from_app_user_target(
                target,
                app_user_id=app_user_id,
                identities=self._identities,
                accounts=self._accounts,
            )
            for target in self._targets.targets_for_user(app_user_id)
        ]

    def profiles_for_user_language(
        self,
        user_id: int,
        language_pack_id: str,
    ) -> list[StudyProfile]:
        """Return every user-owned profile for one language, default first."""

        app_user = self._identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(user_id)),
        )
        if app_user is None:
            return []
        return [
            profile_from_target(
                target,
                identities=self._identities,
                accounts=self._accounts,
            )
            for target in self._targets.targets_for_user(app_user.id)
            if target.language_pack_id == language_pack_id.strip()
        ]

    def default_profile_for_user_language(
        self,
        user_id: int,
        language_pack_id: str,
    ) -> StudyProfile | None:
        """Return the user's enabled default profile for one language."""

        return next(
            (
                profile
                for profile in self.profiles_for_user_language(
                    user_id,
                    language_pack_id,
                )
                if profile.is_default
            ),
            None,
        )

    def selected_profile_for_user(self, user_id: int) -> StudyProfile | None:
        """Return the profile explicitly selected by one Discord user."""

        app_user = self._identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(int(user_id)),
        )
        if app_user is None:
            return None
        target = self._targets.selected_target(app_user.id)
        return (
            profile_from_target(
                target,
                identities=self._identities,
                accounts=self._accounts,
            )
            if target is not None
            else None
        )

    def select_profile_for_user(self, user_id: int, profile_id: str) -> None:
        """Persist the active profile selection for one Discord user."""

        with self._unit_of_work.open() as work:
            profile = self._profile_by_id(
                profile_id,
                identities=work.identities,
                accounts=work.accounts,
                targets=work.targets,
            )
            if profile is None:
                raise LookupError(f"study profile not found: {profile_id}")
            app_user = work.identities.ensure_user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(user_id)),
                f"Discord User {int(user_id)}",
            )
            require_profile_metadata_write_ready(work.accounts, app_user.id)
            work.targets.select_target(app_user.id, profile_id)

    def clear_profile_selection_for_user(self, user_id: int) -> None:
        """Remove one user's explicit profile selection."""

        with self._unit_of_work.open() as work:
            app_user = work.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(user_id)),
            )
            if app_user is not None:
                require_profile_metadata_write_ready(work.accounts, app_user.id)
                work.targets.clear_selection(app_user.id)

    def default_profile(self, fallback: StudyProfile) -> StudyProfile:
        """Return the stored default profile or the supplied configured fallback."""

        target = next(
            (
                candidate
                for candidate in self._targets.list_targets()
                if candidate.app_user_id is None
                and candidate.default_for_language
            ),
            None,
        )
        return (
            profile_from_target(
                target,
                identities=self._identities,
                accounts=self._accounts,
            )
            if target is not None
            else fallback
        )

    def set_default_profile_for_user_language(
        self,
        user_id: int,
        profile_id: str,
    ) -> None:
        """Make one owned profile the enabled default for its language."""

        with self._unit_of_work.open() as work:
            profile = self._profile_by_id(
                profile_id,
                identities=work.identities,
                accounts=work.accounts,
                targets=work.targets,
            )
            if profile is None:
                raise LookupError(f"study profile not found: {profile_id}")
            if profile.owner_user_id != int(user_id):
                raise PermissionError(
                    f"study profile not owned by user: {profile_id}"
                )
            app_user = work.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(user_id)),
            )
            if app_user is None:
                raise LookupError(f"study profile owner not found: {profile_id}")
            require_profile_metadata_write_ready(work.accounts, app_user.id)
            work.targets.set_default_target(profile_id)

    def _account_for_profile(
        self,
        profile: StudyProfile,
        app_user_id: int | None,
        *,
        accounts: AnkiAccountRepository,
    ) -> AnkiAccount:
        existing = (
            accounts.account_for_user(app_user_id)
            if app_user_id is not None
            else None
        )
        if existing is None and app_user_id is None:
            account_id = f"system-{profile.anki_runtime_id}"
            existing = accounts.account_by_id(account_id)
        account_id = (
            existing.account_id if existing is not None else f"user-{app_user_id}"
        )
        if app_user_id is None and existing is None:
            account_id = f"system-{profile.anki_runtime_id}"
        return AnkiAccount(
            account_id=account_id,
            app_user_id=app_user_id,
            display_label=existing.display_label if existing else "",
            anki_runtime_id=profile.anki_runtime_id,
            anki_profile_name=(
                existing.anki_profile_name
                if existing is not None
                else (
                    anki_profile_name_for_discord_user(profile.owner_user_id)
                    if profile.owner_user_id is not None
                    else IDLE_ANKI_PROFILE_NAME
                )
            ),
            registration_status=(
                existing.registration_status if existing else "unregistered"
            ),
            sync_status=existing.sync_status if existing else "idle",
            last_sync_at=existing.last_sync_at if existing else "",
            last_sync_error=existing.last_sync_error if existing else "",
            registration_payload_json=(
                existing.registration_payload_json if existing else "{}"
            ),
            created_at=existing.created_at if existing else "",
            updated_at=existing.updated_at if existing else "",
        )

    def _profile_by_id(
        self,
        profile_id: str,
        *,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        targets: StudyTargetRepository,
    ) -> StudyProfile | None:
        target = targets.target_by_id(profile_id)
        if target is None or not target.enabled:
            return None
        return profile_from_target(
            target,
            identities=identities,
            accounts=accounts,
        )
