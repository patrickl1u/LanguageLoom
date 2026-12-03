"""Tests for canonical Anki-account persistence."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.users import AnkiAccount, AnkiRuntime
from tests.helpers.canonical_users import canonical_user_adapters


class SqliteAnkiAccountRepositoryTests(unittest.TestCase):
    def test_success_timestamp_survives_failure_but_not_account_replacement(self):
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            _configure_runtime(users)
            user = users.identities.create_user("Sync history")
            users.accounts.upsert_account(_account("account-history", user.id))
            users.accounts.record_account_sync_result(user.id, "succeeded")
            successful = users.accounts.account_for_user(user.id)
            self.assertTrue(successful.last_successful_sync_at)
            with users.database.connect() as connection:
                connection.execute(
                    "UPDATE anki_accounts SET last_successful_sync_at='2026-01-01' WHERE app_user_id=?",
                    (user.id,),
                )
            successful = users.accounts.account_for_user(user.id)
            users.accounts.record_account_sync_result(user.id, "blocked", "conflict")
            failed = users.accounts.account_for_user(user.id)
            self.assertEqual(failed.last_successful_sync_at, successful.last_successful_sync_at)
            users.accounts.upsert_account(replace(failed, display_label="Renamed"))
            self.assertEqual(users.accounts.account_for_user(user.id).last_successful_sync_at,
                             successful.last_successful_sync_at)
            replaced = users.accounts.upsert_account(replace(failed, anki_profile_name="NewAccount"))
            self.assertEqual(replaced.last_successful_sync_at, "")

    def test_account_and_user_ownership_are_immutable(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            _configure_runtime(users)
            first_user = users.identities.create_user("First")
            second_user = users.identities.create_user("Second")
            account = users.accounts.upsert_account(
                _account("account-first", first_user.id)
            )

            updated = users.accounts.upsert_account(
                replace(account, display_label="Updated")
            )
            with self.assertRaisesRegex(
                PermissionError,
                "ownership cannot be changed",
            ):
                users.accounts.upsert_account(
                    replace(account, app_user_id=second_user.id)
                )
            with self.assertRaisesRegex(
                PermissionError,
                "already owns another",
            ):
                users.accounts.upsert_account(
                    _account("account-replacement", first_user.id)
                )

            stored = users.accounts.account_by_id(account.account_id)
            self.assertEqual(updated.display_label, "Updated")
            self.assertIsNotNone(stored)
            self.assertEqual(stored.app_user_id, first_user.id)
            self.assertIsNone(users.accounts.account_for_user(second_user.id))

    def test_payload_and_sync_updates_require_the_existing_user_account(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            _configure_runtime(users)
            app_user = users.identities.create_user("Account User")
            users.accounts.upsert_account(_account("account-user", app_user.id))

            updated = users.accounts.update_registration_payload(
                app_user.id,
                '{"syncKey":"updated"}',
            )
            users.accounts.record_account_sync_result(
                app_user.id,
                "failed",
                "x" * 2100,
            )
            failed = users.accounts.account_for_user(app_user.id)

            self.assertEqual(
                updated.registration_payload,
                {"syncKey": "updated"},
            )
            self.assertIsNotNone(failed)
            self.assertEqual(failed.sync_status, "failed")
            self.assertEqual(len(failed.last_sync_error), 2000)
            with self.assertRaisesRegex(LookupError, "not found"):
                users.accounts.update_registration_payload(999, "{}")


def _configure_runtime(users) -> None:
    users.runtimes.upsert_runtime(
        AnkiRuntime(
            runtime_id="primary",
            display_name="Primary",
            anki_connect_url="http://anki:8765",
            enabled=True,
            created_at="",
            updated_at="",
        )
    )


def _account(account_id: str, app_user_id: int) -> AnkiAccount:
    return AnkiAccount(
        account_id=account_id,
        app_user_id=app_user_id,
        display_label="Account",
        anki_runtime_id="primary",
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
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
