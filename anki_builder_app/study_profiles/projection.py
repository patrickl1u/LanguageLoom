"""Project canonical study-target records into runtime study profiles."""

from __future__ import annotations

from anki_builder_app.study_targets.models import StudyTarget
from collections.abc import Sequence

from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount, ExternalIdentity
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)

from .models import StudyProfile


class MissingStudyProfileOwnerIdentityError(RuntimeError):
    """An owned target cannot be projected without its Discord owner identity."""


def profile_from_target(
    target: StudyTarget,
    *,
    identities: UserIdentityRepository,
    accounts: AnkiAccountRepository,
) -> StudyProfile:
    """Project a target using account and identity data from one read scope."""

    account = accounts.account_by_id(target.anki_account_id)
    identity = (
        identities.identity_for_user(target.app_user_id, DISCORD_IDENTITY_PROVIDER)
        if target.app_user_id is not None else None
    )
    return profile_from_target_values(target, account=account, identity=identity)


def profile_from_target_values(
    target: StudyTarget,
    *,
    account: AnkiAccount | None,
    identity: ExternalIdentity | None,
) -> StudyProfile:
    """Project explicit read values with the same account and owner fences."""

    if account is None:
        raise RuntimeError(
            f"Anki account not found for study target: {target.target_id}"
        )
    if account.account_id != target.anki_account_id or account.app_user_id != target.app_user_id:
        raise PermissionError(
            f"study target account owner does not match target owner: {target.target_id}"
        )
    owner_user_id: int | None = None
    if target.app_user_id is not None:
        if identity is None:
            raise MissingStudyProfileOwnerIdentityError(
                "study target owner identity is missing: "
                f"{target.target_id}"
            )
        if identity.app_user_id != target.app_user_id or identity.provider != DISCORD_IDENTITY_PROVIDER:
            raise PermissionError(f"study target owner identity does not match: {target.target_id}")
        owner_user_id = int(identity.provider_subject)
    return _profile_from_target(target, runtime_id=account.anki_runtime_id, owner_user_id=owner_user_id)


def profiles_from_inventory(
    targets: Sequence[StudyTarget],
    accounts: Sequence[AnkiAccount],
    identities: Sequence[ExternalIdentity],
) -> list[StudyProfile]:
    """Preserve target order while excluding orphaned owners, never sharing them."""

    accounts_by_id = {account.account_id: account for account in accounts}
    identities_by_user = {
        identity.app_user_id: identity for identity in identities
        if identity.provider == DISCORD_IDENTITY_PROVIDER
    }
    profiles = []
    for target in targets:
        try:
            profile = profile_from_target_values(
                target,
                account=accounts_by_id.get(target.anki_account_id),
                identity=identities_by_user.get(target.app_user_id) if target.app_user_id is not None else None,
            )
        except MissingStudyProfileOwnerIdentityError:
            continue
        profiles.append(profile)
    return profiles


def profile_from_app_user_target(
    target: StudyTarget,
    *,
    app_user_id: int,
    identities: UserIdentityRepository,
    accounts: AnkiAccountRepository,
) -> StudyProfile:
    """Project a target selected through one exact canonical-user scope.

    Background account work remains valid while an application user is not
    Discord-addressable.  The explicit app-user match is the ownership
    boundary; callers must not use this projection for global discovery or
    request-facing profile lookup.
    """

    if type(app_user_id) is not int or target.app_user_id != app_user_id:
        raise PermissionError(
            f"study target is outside the requested app-user scope: {target.target_id}"
        )
    account = accounts.account_by_id(target.anki_account_id)
    if account is None or account.app_user_id != target.app_user_id:
        raise PermissionError(
            f"study target account is outside the requested app-user scope: {target.target_id}"
        )
    identity = identities.identity_for_user(
        app_user_id,
        DISCORD_IDENTITY_PROVIDER,
    )
    owner_user_id = (
        int(identity.provider_subject) if identity is not None else None
    )
    return _profile_from_target(
        target,
        runtime_id=account.anki_runtime_id,
        owner_user_id=owner_user_id,
    )


def _profile_from_target(
    target: StudyTarget,
    *,
    runtime_id: str,
    owner_user_id: int | None,
) -> StudyProfile:
    return StudyProfile(
        profile_id=target.target_id,
        display_name=target.display_name,
        anki_runtime_id=runtime_id,
        deck_name=target.deck_name,
        model_name=target.model_name,
        lookup_deck_name=target.lookup_deck_name,
        source_language=target.source_language,
        target_language=target.target_language,
        language_pack_id=target.language_pack_id,
        card_template_id=target.card_template_id,
        owner_user_id=owner_user_id,
        guild_id=target.guild_id,
        channel_id=target.channel_id,
        is_default=target.default_for_language,
        example_difficulty=target.example_difficulty,
    )
