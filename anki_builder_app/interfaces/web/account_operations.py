"""Canonical account operations shared by web feature routers."""

from __future__ import annotations

from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.user_sync.ports import AnkiUserSyncQueue
from anki_builder_app.user_sync.workflow import syncable_profiles_for_app_user
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users import (
    DISCORD_IDENTITY_PROVIDER,
    AnkiAccount,
)
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)


def account_for_discord_user(
    identities: UserIdentityRepository,
    accounts: AnkiAccountRepository,
    discord_user_id: int,
) -> AnkiAccount | None:
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
    )
    return accounts.account_for_user(app_user.id) if app_user is not None else None


def app_user_id_for_discord_user(
    identities: UserIdentityRepository,
    discord_user_id: int,
) -> int | None:
    app_user = identities.user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
    )
    return app_user.id if app_user is not None else None


def ensure_app_user_id_for_discord_user(
    identities: UserIdentityRepository,
    discord_user_id: int,
) -> int:
    app_user = identities.ensure_user_for_identity(
        DISCORD_IDENTITY_PROVIDER,
        str(int(discord_user_id)),
        f"Discord User {int(discord_user_id)}",
    )
    return app_user.id


def discord_user_id_for_account(
    identities: UserIdentityRepository,
    account: AnkiAccount,
) -> int | None:
    if account.app_user_id is None:
        return None
    return discord_user_id_for_app_user(identities, account.app_user_id)


def discord_user_id_for_app_user(
    identities: UserIdentityRepository,
    app_user_id: int,
) -> int | None:
    identity = identities.identity_for_user(
        app_user_id,
        DISCORD_IDENTITY_PROVIDER,
    )
    return int(identity.provider_subject) if identity is not None else None


def enqueue_account_sync(
    queue: AnkiUserSyncQueue,
    profiles: StudyProfileRepository,
    account: AnkiAccount,
) -> AnkiUserSyncQueueJob:
    if account.app_user_id is None:
        raise LookupError(
            f"registered Anki account has no application user: {account.account_id}"
        )
    return queue.enqueue(
        app_user_id=account.app_user_id,
        profile_count=len(
            syncable_profiles_for_app_user(profiles, account.app_user_id)
        ),
        require_registered=True,
    )
