"""Tests for enqueueing canonical user-sync work."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.helpers.canonical_users import canonical_user_adapters

from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.user_sync.models import AnkiUserSyncQueueJob
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.user_sync.workflow import AnkiUserSyncWorkflow
from anki_builder_app.users import AnkiAccount


class AnkiUserSyncWorkflowTests(unittest.TestCase):
    def test_registered_account_queues_only_supported_language_profiles(
        self,
    ) -> None:
        queue = _Queue()
        workflow = AnkiUserSyncWorkflow(
            accounts=_Accounts(_account("registered")),
            profiles=_Profiles(
                [
                    _profile("chinese", "chinese"),
                    _profile("japanese", "japanese"),
                    _profile("other", "korean"),
                ]
            ),
            queue=queue,
        )

        result = workflow.enqueue_for_user(7)

        self.assertIs(result, queue.result)
        self.assertEqual(queue.enqueued, [(7, 2, True)])

    def test_missing_or_unregistered_account_is_rejected(self) -> None:
        profiles = _Profiles([_profile("chinese", "chinese")])
        for account in (None, _account("syncing")):
            with self.subTest(account=account):
                queue = _Queue()
                workflow = AnkiUserSyncWorkflow(
                    accounts=_Accounts(account),
                    profiles=profiles,
                    queue=queue,
                )

                with self.assertRaisesRegex(
                    LookupError,
                    "registration is required",
                ):
                    workflow.enqueue_for_user(7)

                self.assertEqual(queue.enqueued, [])

    def test_stale_registered_read_cannot_enqueue_during_maintenance(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Discord Enqueue Race")
            stale_registered = users.accounts.upsert_account(
                replace(
                    _account("registered"),
                    account_id=f"user-{app_user.id}",
                    app_user_id=app_user.id,
                    anki_profile_name=f"AnkiBuilderUser-{app_user.id}",
                )
            )
            owner = "maintenance:target_clone:operation-456"
            users.accounts.upsert_account(
                replace(
                    stale_registered,
                    registration_status="maintenance",
                    sync_status=owner,
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            workflow = AnkiUserSyncWorkflow(
                accounts=_Accounts(stale_registered, app_user_id=app_user.id),
                profiles=_Profiles([], app_user_id=app_user.id),
                queue=queue,
            )

            with self.assertRaisesRegex(
                LookupError,
                "registration is required",
            ):
                workflow.enqueue_for_user(app_user.id)
            account = users.accounts.account_for_user(app_user.id)
            jobs = queue.list_jobs()

        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.registration_status, "maintenance")
        self.assertEqual(account.sync_status, owner)


class _Accounts:
    def __init__(
        self,
        account: AnkiAccount | None,
        *,
        app_user_id: int = 7,
    ) -> None:
        self.account = account
        self.app_user_id = app_user_id

    def account_for_user(self, app_user_id: int) -> AnkiAccount | None:
        if app_user_id != self.app_user_id:
            raise AssertionError(app_user_id)
        return self.account


class _Profiles:
    def __init__(
        self,
        profiles: list[StudyProfile],
        *,
        app_user_id: int = 7,
    ) -> None:
        self.profiles = profiles
        self.app_user_id = app_user_id

    def profiles_for_app_user(self, app_user_id: int) -> list[StudyProfile]:
        if app_user_id != self.app_user_id:
            raise AssertionError(app_user_id)
        return self.profiles


class _Queue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[int, int, bool]] = []
        self.result = AnkiUserSyncQueueJob(
            id="job",
            app_user_id=7,
            status="pending",
            attempts=0,
            max_attempts=3,
            error_text="",
            profile_count=2,
            created_at="",
            updated_at="",
        )

    def enqueue(
        self,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
        require_registered: bool = False,
    ) -> AnkiUserSyncQueueJob:
        if max_attempts != 3:
            raise AssertionError(max_attempts)
        self.enqueued.append((app_user_id, profile_count, require_registered))
        return self.result


def _account(status: str) -> AnkiAccount:
    return AnkiAccount(
        account_id="user-7",
        app_user_id=7,
        display_label="Account",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderUser-7",
        registration_status=status,
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


def _profile(profile_id: str, language_pack_id: str) -> StudyProfile:
    return replace(
        StudyProfile(
            profile_id=profile_id,
            display_name=profile_id.title(),
            anki_runtime_id="primary",
            deck_name=profile_id.title(),
            model_name="Model",
            owner_user_id=7,
        ),
        language_pack_id=language_pack_id,
    )


if __name__ == "__main__":
    unittest.main()
