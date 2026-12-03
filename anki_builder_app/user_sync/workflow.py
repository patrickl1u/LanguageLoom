"""Application workflow for enqueueing user-level Anki sync."""

from __future__ import annotations

from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.ports import AnkiAccountRepository

from .models import AnkiUserSyncQueueJob, SYNCABLE_LANGUAGE_PACK_IDS
from .ports import AnkiUserSyncQueue


class AnkiUserSyncWorkflow:
    """Queue AnkiWeb sync work for a registered application user."""

    def __init__(
        self,
        *,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        queue: AnkiUserSyncQueue,
    ) -> None:
        self.accounts = accounts
        self.profiles = profiles
        self.queue = queue

    def enqueue_for_user(self, app_user_id: int) -> AnkiUserSyncQueueJob:
        """Queue user sync, requiring a registered AnkiWeb account."""

        account = self.accounts.account_for_user(app_user_id)
        if account is None or account.registration_status != "registered":
            raise LookupError("AnkiWeb registration is required before syncing.")
        return self.queue.enqueue(
            app_user_id=app_user_id,
            profile_count=len(
                syncable_profiles_for_app_user(self.profiles, app_user_id)
            ),
            require_registered=True,
        )


def syncable_profiles_for_app_user(
    repository: StudyProfileRepository,
    app_user_id: int,
) -> list[StudyProfile]:
    """Return Chinese/Japanese profiles owned by one application user."""

    return [
        profile
        for profile in repository.profiles_for_app_user(app_user_id)
        if profile.language_pack_id in SYNCABLE_LANGUAGE_PACK_IDS
    ]
