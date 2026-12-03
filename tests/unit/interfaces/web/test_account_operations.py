"""Tests for canonical account operations shared by web routers."""

from __future__ import annotations

from contextlib import contextmanager
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from tests.helpers.canonical_users import canonical_user_adapters, seed_registered_account

from anki_builder_app.interfaces.web.account_operations import (
    account_for_discord_user,
    app_user_id_for_discord_user,
    discord_user_id_for_account,
    enqueue_account_sync,
    ensure_app_user_id_for_discord_user,
)
from anki_builder_app.registration.publication import (
    RegistrationPublicationService,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.users import AnkiAccount, AnkiRuntime


class AccountOperationTests(unittest.TestCase):
    def test_identity_operations_use_canonical_discord_identity(self) -> None:
        identities = FakeIdentityRepository()

        app_user_id = ensure_app_user_id_for_discord_user(identities, 7)

        self.assertEqual(app_user_id, 70)
        self.assertEqual(app_user_id_for_discord_user(identities, 7), 70)

    def test_account_and_identity_reads_use_canonical_discord_identity(self) -> None:
        identities = FakeIdentityRepository()
        accounts = FakeAccountRepository()
        identities.ensure_user_for_identity("discord", "7", "Discord User 7")

        account = seed_registered_account(
            identities,
            accounts,
            SimpleNamespace(anki_runtime_id="primary"),
            discord_user_id=7,
            display_label="Registered Japanese",
            registration_payload={"syncKey": "value"},
        )

        self.assertEqual(account.display_label, "Registered Japanese")
        self.assertEqual(account.registration_payload, {"syncKey": "value"})
        self.assertIs(
            account_for_discord_user(identities, accounts, 7),
            account,
        )
        self.assertEqual(discord_user_id_for_account(identities, account), 7)

    def test_enqueue_counts_only_syncable_profiles_and_rejects_shared_account(self) -> None:
        identities = FakeIdentityRepository()
        accounts = FakeAccountRepository()
        account = seed_registered_account(
            identities,
            accounts,
            SimpleNamespace(anki_runtime_id="primary"),
            discord_user_id=7,
            display_label="Account",
            registration_payload={},
        )
        queue = FakeQueue()
        profiles = SimpleNamespace(
            profiles_for_app_user=lambda app_user_id: [
                SimpleNamespace(language_pack_id="chinese"),
                SimpleNamespace(language_pack_id="custom"),
            ]
        )

        job = enqueue_account_sync(queue, profiles, account)

        self.assertEqual(job.profile_count, 1)
        self.assertEqual(job.app_user_id, account.app_user_id)
        with self.assertRaisesRegex(LookupError, "no application user"):
            enqueue_account_sync(
                queue,
                profiles,
                SimpleNamespace(account_id="shared", app_user_id=None),
            )

    def test_stale_registered_read_cannot_enqueue_during_maintenance(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            app_user = users.identities.create_user("Web Enqueue Race")
            stale_registered = users.accounts.upsert_account(
                replace(_registered_account(), app_user_id=app_user.id)
            )
            owner = "maintenance:profile_recovery:operation-789"
            users.accounts.upsert_account(
                replace(
                    stale_registered,
                    registration_status="maintenance",
                    sync_status=owner,
                )
            )
            queue = SqliteAnkiUserSyncQueueRepository(users.database)
            profiles = SimpleNamespace(profiles_for_app_user=lambda _user_id: [])

            with self.assertRaisesRegex(
                LookupError,
                "registration is required",
            ):
                enqueue_account_sync(queue, profiles, stale_registered)
            account = users.accounts.account_for_user(app_user.id)
            jobs = queue.list_jobs()

        self.assertEqual(jobs, [])
        self.assertIsNotNone(account)
        self.assertEqual(account.registration_status, "maintenance")
        self.assertEqual(account.sync_status, owner)

    def test_reregistration_preserves_newer_worker_projection(self) -> None:
        expected = _registered_account(
            sync_status="pending",
            last_sync_at="2026-08-20T10:00:00Z",
            last_sync_error="old failure",
        )
        current = replace(
            expected,
            sync_status="succeeded",
            last_sync_at="2026-08-23T10:00:00Z",
            last_sync_error="",
        )
        unit_of_work, work = _publication_unit_of_work(current)

        result = RegistrationPublicationService(
            unit_of_work,
            SimpleNamespace(anki_runtime_id="primary"),
        ).publish(
            discord_user_id=7,
            app_user_id=70,
            expected_account=expected,
            profile=_profile(),
            display_label="Re-registered",
            registration_payload={"syncKey": "replacement-key", "syncUser": "same@example.test"},
            registration_session_id="registration-session",
        )

        persisted = work.accounts.upsert_account.call_args.args[0]
        self.assertEqual(persisted.account_id, expected.account_id)
        self.assertEqual(persisted.sync_status, "succeeded")
        self.assertEqual(persisted.last_sync_at, "2026-08-23T10:00:00Z")
        self.assertEqual(persisted.last_sync_error, "")
        self.assertEqual(
            json.loads(persisted.registration_payload_json),
            {"syncKey": "replacement-key", "syncUser": "same@example.test",
             "ankiBuilderAccountBindingVersion": 1},
        )
        self.assertTrue(result.target.default_for_language)
        work.targets.select_target.assert_called_once_with(70, "web-7-chinese")
        work.sync_queue.enqueue.assert_called_once_with(
            app_user_id=70,
            profile_count=1,
        )
        self.assertEqual(unit_of_work.open.call_count, 1)

    def test_reregistration_rejects_maintenance_or_changed_binding(self) -> None:
        expected = _registered_account()
        conflicts = (
            replace(expected, registration_status="maintenance"),
            replace(expected, anki_profile_name="other-profile"),
        )
        for current in conflicts:
            with self.subTest(current=current):
                unit_of_work, work = _publication_unit_of_work(current)

                with self.assertRaisesRegex(
                    PermissionError,
                    "changed or entered maintenance",
                ):
                    _publish(unit_of_work, expected_account=expected)

                work.accounts.upsert_account.assert_not_called()
                work.targets.upsert_target.assert_not_called()
                work.sync_queue.enqueue.assert_not_called()

    def test_reregistration_rejects_rotated_credentials(self) -> None:
        expected = _registered_account()
        current = replace(
            expected,
            registration_payload_json='{"syncKey":"newer-key"}',
        )
        unit_of_work, work = _publication_unit_of_work(current)

        with self.assertRaisesRegex(
            PermissionError,
            "changed or entered maintenance",
        ):
            _publish(unit_of_work, expected_account=expected)

        work.accounts.upsert_account.assert_not_called()
        work.targets.upsert_target.assert_not_called()
        work.sync_queue.enqueue.assert_not_called()

    def test_reregistration_rejects_every_concurrent_sync_fence(self) -> None:
        expected = _registered_account()
        fences = (
            ("has_active_lease", "active"),
            ("has_unresolved_for_user", "unresolved"),
            ("has_unfinished_mutation_recovery", "recovery"),
            ("has_unfinished_sync", "pending"),
        )
        for method_name, message in fences:
            with self.subTest(fence=method_name):
                unit_of_work, work = _publication_unit_of_work(expected)
                owner = (
                    work.mutation_outcomes
                    if method_name == "has_unresolved_for_user"
                    else work.sync_queue
                )
                getattr(owner, method_name).return_value = True

                with self.assertRaisesRegex(RuntimeError, message):
                    _publish(unit_of_work, expected_account=expected)

                work.accounts.upsert_account.assert_not_called()
                work.targets.upsert_target.assert_not_called()
                work.sync_queue.enqueue.assert_not_called()

    def test_first_registration_allows_clean_state_but_rejects_orphaned_armed_intent(
        self,
    ) -> None:
        clean_unit_of_work, clean_work = _publication_unit_of_work(None)

        result = _publish(clean_unit_of_work, expected_account=None)

        self.assertEqual(result.account.account_id, "user-70")
        self.assertTrue(result.account.anki_profile_name.startswith("AnkiBuilderAccount-70-"))
        clean_work.accounts.upsert_account.assert_called_once()

        fenced_unit_of_work, fenced_work = _publication_unit_of_work(None)
        fenced_work.mutation_outcomes.has_unresolved_for_user.return_value = True

        with self.assertRaisesRegex(RuntimeError, "unresolved"):
            _publish(fenced_unit_of_work, expected_account=None)

        fenced_work.accounts.upsert_account.assert_not_called()
        fenced_work.targets.upsert_target.assert_not_called()

    def test_first_registration_promotes_exact_unregistered_account(self) -> None:
        expected = _unregistered_account()
        unit_of_work, work = _publication_unit_of_work(expected)

        result = _publish(unit_of_work, expected_account=expected)

        self.assertEqual(result.account.account_id, expected.account_id)
        self.assertEqual(result.account.registration_status, "syncing")
        self.assertEqual(
            result.account.registration_payload_json,
            '{"ankiBuilderAccountBindingVersion":1,"syncKey":"replacement-key"}',
        )
        work.sync_queue.enqueue.assert_called_once_with(
            app_user_id=70,
            profile_count=1,
        )

    def test_first_registration_rejects_changed_or_dirty_unregistered_account(
        self,
    ) -> None:
        expected = _unregistered_account()
        changed = replace(expected, display_label="Concurrent update")
        unit_of_work, work = _publication_unit_of_work(changed)

        with self.assertRaisesRegex(
            PermissionError,
            "unregistered Anki account changed",
        ):
            _publish(unit_of_work, expected_account=expected)

        work.accounts.upsert_account.assert_not_called()
        work.targets.upsert_target.assert_not_called()
        work.sync_queue.enqueue.assert_not_called()

        dirty_accounts = (
            replace(expected, sync_status="pending"),
            replace(expected, last_sync_error="previous failure"),
            replace(expected, registration_payload_json='{"syncKey":"stale"}'),
        )
        for dirty_account in dirty_accounts:
            with self.subTest(dirty_account=dirty_account):
                unit_of_work, work = _publication_unit_of_work(dirty_account)

                with self.assertRaisesRegex(
                    PermissionError,
                    "unregistered Anki account changed",
                ):
                    _publish(unit_of_work, expected_account=dirty_account)

                work.accounts.upsert_account.assert_not_called()
                work.targets.upsert_target.assert_not_called()
                work.sync_queue.enqueue.assert_not_called()

    def test_registration_publish_rolls_back_every_write_when_enqueue_fails(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            adapters = canonical_user_adapters(
                Path(temp_dir) / "registration.sqlite3"
            )
            adapters.runtimes.upsert_runtime(
                AnkiRuntime(
                    runtime_id="primary",
                    display_name="Primary",
                    anki_connect_url="http://anki:8765",
                    enabled=True,
                    created_at="",
                    updated_at="",
                )
            )
            app_user = adapters.identities.ensure_user_for_identity(
                "discord",
                "7",
                "Discord User 7",
            )
            failing_factory = _FailingEnqueueUnitOfWork(adapters.unit_of_work)

            with self.assertRaisesRegex(RuntimeError, "enqueue failed"):
                RegistrationPublicationService(
                    failing_factory,
                    SimpleNamespace(anki_runtime_id="primary"),
                ).publish(
                    discord_user_id=7,
                    app_user_id=app_user.id,
                    expected_account=None,
                    profile=_profile(),
                    display_label="Registered",
                    registration_payload={"syncKey": "replacement-key"},
                    registration_session_id="registration-session",
                )

            stored_user = adapters.identities.user_for_identity("discord", "7")
            stored_account = adapters.accounts.account_for_user(app_user.id)
            stored_target = adapters.targets.target_by_id("web-7-chinese")

        self.assertEqual(stored_user.display_name, "Discord User 7")
        self.assertIsNone(stored_account)
        self.assertIsNone(stored_target)


def _registered_account(
    *,
    sync_status: str = "succeeded",
    last_sync_at: str = "2026-08-23T09:00:00Z",
    last_sync_error: str = "",
) -> AnkiAccount:
    return AnkiAccount(
        account_id="account-70",
        app_user_id=70,
        display_label="Registered",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderUser-7",
        registration_status="registered",
        sync_status=sync_status,
        last_sync_at=last_sync_at,
        last_sync_error=last_sync_error,
        registration_payload_json='{"syncKey":"original-key","syncUser":"same@example.test","ankiBuilderAccountBindingVersion":1}',
        created_at="2026-08-01T00:00:00Z",
        updated_at="2026-08-23T09:00:00Z",
    )


def _unregistered_account() -> AnkiAccount:
    return AnkiAccount(
        account_id="user-70",
        app_user_id=70,
        display_label="Discord User 7",
        anki_runtime_id="primary",
        anki_profile_name="AnkiBuilderUser-7",
        registration_status="unregistered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="2026-08-23T09:00:00Z",
        updated_at="2026-08-23T09:00:00Z",
    )


def _profile() -> StudyProfile:
    return StudyProfile(
        profile_id="web-7-chinese",
        display_name="Chinese",
        anki_runtime_id="primary",
        deck_name="Chinese",
        model_name="Chinese JSON Vocab+++",
        lookup_deck_name="",
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        owner_user_id=7,
    )


def _publication_unit_of_work(
    account: AnkiAccount | None,
) -> tuple[MagicMock, MagicMock]:
    work = MagicMock()
    work.identities.user_for_identity.return_value = SimpleNamespace(
        id=70,
        display_name="Discord User 7",
    )
    work.accounts.account_for_user.return_value = account
    work.accounts.upsert_account.side_effect = lambda candidate: candidate
    work.targets.target_by_id.return_value = None
    work.targets.upsert_target.side_effect = lambda candidate: candidate
    work.targets.targets_for_user.return_value = [object()]
    work.sync_queue.has_active_lease.return_value = False
    work.mutation_outcomes.has_unresolved_for_user.return_value = False
    work.sync_queue.has_unfinished_mutation_recovery.return_value = False
    work.sync_queue.has_unfinished_sync.return_value = False
    work.sync_queue.enqueue.return_value = SimpleNamespace(id="sync-job")
    unit_of_work = MagicMock()
    unit_of_work.open.return_value.__enter__.return_value = work
    return unit_of_work, work


def _publish(
    unit_of_work: MagicMock,
    *,
    expected_account: AnkiAccount | None,
):
    return RegistrationPublicationService(
        unit_of_work,
        SimpleNamespace(anki_runtime_id="primary"),
    ).publish(
        discord_user_id=7,
        app_user_id=70,
        expected_account=expected_account,
        profile=_profile(),
        display_label="Registered",
        registration_payload={"syncKey": "replacement-key"},
        registration_session_id="registration-session",
    )


class _FailingEnqueueUnitOfWork:
    def __init__(self, delegate) -> None:
        self.delegate = delegate

    @contextmanager
    def open(self):
        with self.delegate.open() as work:
            work.sync_queue = _FailingEnqueueQueue(work.sync_queue)
            yield work


class _FailingEnqueueQueue:
    def __init__(self, delegate) -> None:
        self.delegate = delegate

    def __getattr__(self, name: str):
        return getattr(self.delegate, name)

    def enqueue(self, **_kwargs):
        raise RuntimeError("enqueue failed")


class FakeQueue:
    def enqueue(
        self,
        *,
        app_user_id: int,
        profile_count: int,
        require_registered: bool = False,
    ):
        if not require_registered:
            raise AssertionError("web sync must atomically require registration")
        return SimpleNamespace(
            id="job",
            app_user_id=app_user_id,
            profile_count=profile_count,
        )


class FakeIdentityRepository:
    def __init__(self) -> None:
        self.app_users: dict[str, SimpleNamespace] = {}
        self.updated_users: list[tuple[int, str, str]] = []

    def ensure_user_for_identity(
        self,
        provider: str,
        subject: str,
        display_name: str,
    ):
        self.assert_provider(provider)
        user = self.app_users.get(subject)
        if user is None:
            user = SimpleNamespace(
                id=int(subject) * 10,
                display_name=display_name,
                status="active",
            )
            self.app_users[subject] = user
        return user

    def user_for_identity(self, provider: str, subject: str):
        self.assert_provider(provider)
        return self.app_users.get(subject)

    def update_user(
        self,
        app_user_id: int,
        display_name: str,
        *,
        status: str = "active",
    ):
        self.updated_users.append((app_user_id, display_name, status))
        user = SimpleNamespace(
            id=app_user_id,
            display_name=display_name,
            status=status,
        )
        for subject, existing in self.app_users.items():
            if existing.id == app_user_id:
                self.app_users[subject] = user
        return user

    def identity_for_user(self, app_user_id: int, provider: str):
        self.assert_provider(provider)
        for subject, user in self.app_users.items():
            if user.id == app_user_id:
                return SimpleNamespace(provider_subject=subject)
        return None

    def assert_provider(self, provider: str) -> None:
        if provider != "discord":
            raise AssertionError(provider)


class FakeAccountRepository:
    def __init__(self) -> None:
        self.accounts: dict[int, object] = {}

    def account_for_user(self, app_user_id: int):
        return self.accounts.get(app_user_id)

    def upsert_account(self, account):
        self.accounts[account.app_user_id] = account
        return account

if __name__ == "__main__":
    unittest.main()
