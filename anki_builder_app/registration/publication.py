"""Atomic publication of a completed browser registration."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from anki_builder_app.configuration.runtime import BotConfig
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount
from anki_builder_app.users.profile_names import (
    new_anki_account_profile_name,
)
from anki_builder_app.users.ankiweb_identity import (
    ACCOUNT_BINDING_VERSION_KEY,
    same_ankiweb_account,
    registration_sync_state,
)


@dataclass(frozen=True, slots=True)
class RegistrationPublication:
    """Canonical result of publishing a completed web registration."""

    account: AnkiAccount
    target: StudyTarget
    sync_job: AnkiUserSyncQueueJob


@dataclass(frozen=True, slots=True)
class RegistrationPublicationService:
    """Publish registration state through one canonical transaction."""

    unit_of_work: CanonicalUnitOfWorkFactory
    config: BotConfig

    def publish(
        self,
        *,
        discord_user_id: int,
        app_user_id: int,
        expected_account: AnkiAccount | None,
        profile: StudyProfile,
        display_label: str,
        registration_payload: object,
        registration_session_id: str,
    ) -> RegistrationPublication:
        """Atomically publish account, target, selection, and initial sync work."""

        registration_payload = registration_sync_state(registration_payload)
        cleaned_label = display_label.strip() or f"Discord User {discord_user_id}"
        payload_json = json.dumps(
            registration_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        with self.unit_of_work.open() as work:
            app_user = work.identities.user_for_identity(
                DISCORD_IDENTITY_PROVIDER,
                str(int(discord_user_id)),
            )
            if app_user is None or app_user.id != int(app_user_id):
                raise PermissionError(
                    "Registration user ownership changed before it could be published."
                )
            if profile.owner_user_id != int(discord_user_id):
                raise PermissionError(
                    "Registration target ownership does not match the browser user."
                )

            current_account = work.accounts.account_for_user(app_user.id)
            _require_registration_publish_ready(
                work,
                app_user_id=app_user.id,
                expected_account=expected_account,
                current_account=current_account,
            )
            runtime_id = (
                current_account.anki_runtime_id
                if current_account is not None
                else self.config.anki_runtime_id
            )
            if profile.anki_runtime_id != runtime_id:
                raise PermissionError(
                    "Registration target runtime does not match the Anki account."
                )

            if cleaned_label and app_user.display_name in {
                f"Discord User {int(discord_user_id)}",
                f"Web User {int(discord_user_id)}",
            }:
                work.identities.update_user(app_user.id, cleaned_label)

            candidate = _published_account(
                current=current_account,
                config=self.config,
                app_user_id=app_user.id,
                display_label=cleaned_label,
                registration_payload_json=payload_json,
            )
            replacing = (
                current_account is not None
                and current_account.registration_status != "unregistered"
                and current_account.anki_profile_name != candidate.anki_profile_name
            )
            if replacing:
                assert current_account is not None
                work.accounts.retain_replaced_account(
                    current_account,
                    replacement_profile_name=candidate.anki_profile_name,
                )
                # A previous account's targets must never be provisioned on
                # the new server. Their original metadata is retained above.
                for old_target in work.targets.targets_for_user(app_user.id):
                    work.targets.upsert_target(
                        replace(old_target, enabled=False, default_for_language=False)
                    )
            account = work.accounts.upsert_account(candidate)
            existing_target = work.targets.target_by_id(profile.profile_id)
            if existing_target is not None and (
                existing_target.app_user_id != app_user.id
                or existing_target.anki_account_id != account.account_id
            ):
                raise PermissionError(
                    f"study target ownership cannot be changed: {profile.profile_id}"
                )
            if existing_target is not None and (replacing or not existing_target.enabled):
                # Old Discord views retain target IDs. Never point one of
                # those IDs at the replacement account's collection.
                profile = replace(
                    profile,
                    profile_id=f"{candidate.anki_profile_name}-{profile.language_pack_id}",
                )
                existing_target = None
            target = work.targets.upsert_target(
                _registration_target(
                    profile,
                    app_user_id=app_user.id,
                    account_id=account.account_id,
                    existing=existing_target,
                )
            )
            work.targets.select_target(app_user.id, target.target_id)
            sync_job = work.sync_queue.enqueue(
                app_user_id=app_user.id,
                profile_count=len(work.targets.targets_for_user(app_user.id)),
            )
            work.registration.complete_publication(
                session_id=registration_session_id,
                app_user_id=app_user.id,
                sync_job_id=sync_job.id,
            )
        return RegistrationPublication(
            account=account,
            target=target,
            sync_job=sync_job,
        )


def _require_registration_publish_ready(
    work: CanonicalUnitOfWork,
    *,
    app_user_id: int,
    expected_account: AnkiAccount | None,
    current_account: AnkiAccount | None,
) -> None:
    if expected_account is None:
        if current_account is not None:
            raise PermissionError(
                "Anki account binding changed before registration was published."
            )
    elif expected_account.registration_status == "unregistered":
        if (
            current_account != expected_account
            or expected_account.sync_status != "idle"
            or expected_account.last_sync_at
            or expected_account.last_sync_error
            or expected_account.registration_payload_json != "{}"
        ):
            raise PermissionError(
                "The unregistered Anki account changed before registration was "
                "published."
            )
    elif (
        current_account is None
        or current_account.account_id != expected_account.account_id
        or current_account.app_user_id != expected_account.app_user_id
        or current_account.anki_runtime_id != expected_account.anki_runtime_id
        or current_account.anki_profile_name != expected_account.anki_profile_name
        or current_account.registration_status not in {"registered", "syncing"}
        or current_account.registration_payload_json
        != expected_account.registration_payload_json
    ):
        raise PermissionError(
            "The registered Anki account changed or entered maintenance before "
            "registration was published."
        )

    if work.sync_queue.has_active_lease(app_user_id):
        raise RuntimeError(
            "Registration cannot finish while Anki synchronization is active."
        )
    if work.mutation_outcomes.has_unresolved_for_user(app_user_id):
        raise RuntimeError(
            "Registration cannot finish while an Anki mutation is unresolved."
        )
    if work.sync_queue.has_unfinished_mutation_recovery(app_user_id):
        raise RuntimeError(
            "Registration cannot finish while Anki mutation recovery is pending."
        )
    if work.sync_queue.has_unfinished_sync(app_user_id):
        raise RuntimeError(
            "Registration cannot finish while Anki synchronization is pending."
        )


def _published_account(
    *,
    current: AnkiAccount | None,
    config: BotConfig,
    app_user_id: int,
    display_label: str,
    registration_payload_json: str,
) -> AnkiAccount:
    payload = json.loads(registration_payload_json)
    current_payload = current.registration_payload if current is not None else None
    if (
        current is not None
        and isinstance(current_payload, dict)
        and current_payload.get(ACCOUNT_BINDING_VERSION_KEY) == 1
        and same_ankiweb_account(current_payload, payload)
    ):
        return replace(
            current,
            display_label=display_label,
            registration_payload_json=registration_payload_json,
        )
    # Legacy registration could overwrite the stored login without changing
    # the physical profile's credentials. Its database identity cannot prove
    # collection ownership, even when the newly exported token is identical.
    # Isolate that connection once, only on this user's explicit registration.
    return AnkiAccount(
        account_id=current.account_id if current is not None else f"user-{app_user_id}",
        app_user_id=app_user_id,
        display_label=display_label,
        anki_runtime_id=(
            current.anki_runtime_id if current is not None else config.anki_runtime_id
        ),
        anki_profile_name=new_anki_account_profile_name(app_user_id),
        registration_status="syncing",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json=registration_payload_json,
        created_at="",
        updated_at="",
    )


def _registration_target(
    profile: StudyProfile,
    *,
    app_user_id: int,
    account_id: str,
    existing: StudyTarget | None,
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
        created_at=existing.created_at if existing is not None else "",
        updated_at=existing.updated_at if existing is not None else "",
        example_difficulty=(
            existing.example_difficulty if existing is not None
            else "beginner" if profile.language_pack_id == "chinese" else "advanced"
        ),
    )
