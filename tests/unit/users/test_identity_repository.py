"""Tests for canonical SQLite user persistence."""

from __future__ import annotations

from anki_builder_app.users.schema import USER_MIGRATIONS

from tests.helpers.canonical_users import canonical_user_adapters

from dataclasses import replace
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.users.models import AnkiAccount


class CanonicalUserRepositoryTests(unittest.TestCase):
    def test_repository_creates_normalized_schema_without_backup_for_new_database(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            repository = canonical_user_adapters(path)

            self.assertEqual(
                repository.database.migration_result.applied_versions,
                tuple(migration.version for migration in USER_MIGRATIONS),
            )
            self.assertIsNone(repository.database.migration_result.backup_path)
            with sqlite3.connect(path) as connection:
                tables = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            self.assertTrue(
                {
                    "schema_migrations",
                    "app_users",
                    "external_identities",
                    "anki_accounts",
                    "study_targets",
                    "study_target_selections",
                    "anki_user_sync_queue",
                    "web_registration_instances",
                    "web_registration_sessions",
                    "web_operator_sessions",
                    "web_operator_session_events",
                    "anki_runtimes",
                    "audit_events",
                }.issubset(tables)
            )

    def test_external_identity_is_unique_and_resolves_internal_user(self) -> None:
        with TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            user = repository.identities.create_user("Alice")
            other = repository.identities.create_user("Bob")
            repository.identities.add_identity(user.id, "discord", "123")

            resolved = repository.identities.user_for_identity("discord", "123")
            self.assertEqual(repository.identities.user_by_id(user.id), user)
            self.assertIsNone(repository.identities.user_by_id(9999))
            self.assertIsNone(repository.identities.user_for_identity("discord", "missing"))
            with self.assertRaises(sqlite3.IntegrityError):
                repository.identities.add_identity(other.id, "discord", "123")

        self.assertEqual(resolved, user)

    def test_user_and_identity_inputs_are_validated(self) -> None:
        with TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")

            with self.assertRaisesRegex(ValueError, "display name"):
                repository.identities.create_user("  ")
            with self.assertRaisesRegex(ValueError, "user status"):
                repository.identities.create_user("Alice", status="pending")
            user = repository.identities.create_user("Alice")
            with self.assertRaisesRegex(ValueError, "identity provider"):
                repository.identities.add_identity(user.id, "", "123")

    def test_users_can_be_listed_updated_and_deleted_canonically(self) -> None:
        with TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            alice = repository.identities.create_user("Alice")
            bob = repository.identities.create_user("Bob")

            updated = repository.identities.update_user(alice.id, "Alice Updated", status="disabled")
            listed = repository.identities.list_users()
            repository.identities.delete_user(bob.id)
            deleted = repository.identities.user_by_id(bob.id)

            with self.assertRaisesRegex(LookupError, "not found"):
                repository.identities.update_user(9999, "Missing")

        self.assertEqual(updated.display_name, "Alice Updated")
        self.assertEqual(updated.status, "disabled")
        self.assertEqual([user.id for user in listed], [alice.id, bob.id])
        self.assertIsNone(deleted)

    def test_registered_account_lifecycle_uses_canonical_storage(self) -> None:
        with TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            alice = repository.identities.create_user("Alice")
            bob = repository.identities.create_user("Bob")
            repository.accounts.upsert_account(_account("account-alice", alice.id))
            repository.accounts.upsert_account(
                replace(
                    _account("account-bob", bob.id),
                    registration_status="disabled",
                )
            )

            registered = repository.accounts.list_accounts()
            all_accounts = repository.accounts.list_accounts(registered_only=False)
            updated = repository.accounts.update_registration_payload(
                alice.id,
                '{"hostNum":4,"syncKey":"new"}',
            )
            repository.accounts.record_account_sync_result(alice.id, "failed", "network down")
            failed = repository.accounts.account_by_id("account-alice")
            repository.accounts.delete_account_for_user(bob.id)
            deleted = repository.accounts.account_for_user(bob.id)

            with self.assertRaisesRegex(LookupError, "not found"):
                repository.accounts.update_registration_payload(9999, "{}")

        self.assertEqual([account.account_id for account in registered], ["account-alice"])
        self.assertEqual(
            [account.account_id for account in all_accounts],
            ["account-alice", "account-bob"],
        )
        self.assertEqual(updated.registration_payload, {"hostNum": 4, "syncKey": "new"})
        self.assertEqual(failed.sync_status, "failed")
        self.assertEqual(failed.last_sync_error, "network down")
        self.assertTrue(failed.last_sync_at)
        self.assertIsNone(deleted)

def _account(account_id: str, app_user_id: int | None) -> AnkiAccount:
    return AnkiAccount(
        account_id=account_id,
        app_user_id=app_user_id,
        display_label="Test Account",
        anki_runtime_id="primary",
        anki_profile_name=(
            f"AnkiBuilderUser-{app_user_id}"
            if app_user_id is not None
            else f"AnkiBuilderSystem-{account_id}"
        ),
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
