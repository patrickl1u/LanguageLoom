"""Tests for atomic persistence across canonical repositories."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sqlite3
from unittest.mock import patch

from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
    SqliteProfileSettingsReader,
)
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.users import AnkiAccount, AnkiRuntime
from anki_builder_app.users.account_repository import (
    SqliteAnkiAccountRepository,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.identity_repository import (
    SqliteUserIdentityRepository,
)
from anki_builder_app.users.runtime_repository import (
    SqliteAnkiRuntimeRepository,
)


class SqliteCanonicalUnitOfWorkTests(unittest.TestCase):
    def test_read_scope_is_consistent_and_rejects_writes(self):
        with TemporaryDirectory() as directory:
            database = RuntimeDatabase.initialize(Path(directory) / "profiles.sqlite3")
            with database.connect() as connection:
                connection.execute("PRAGMA journal_mode = WAL")
            reader = SqliteProfileSettingsReader(database)
            with reader.open() as scope:
                self.assertIsNone(scope.identities.user_by_id(1))
                created = SqliteUserIdentityRepository(database).create_user("New user")
                self.assertIsNone(scope.identities.user_by_id(created.id))
                with self.assertRaises(sqlite3.OperationalError):
                    scope.identities.create_user("Read-only scope")
            with reader.open() as scope:
                self.assertEqual(scope.identities.user_by_id(created.id), created)

    def test_failed_transaction_entry_closes_the_connection(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(Path(temp_dir) / "profiles.sqlite3")
            connection = database.connect(isolation_level=None)
            connection.execute("BEGIN IMMEDIATE")
            factory = SqliteCanonicalUnitOfWorkFactory(database)
            with patch.object(RuntimeDatabase, "connect", return_value=connection):
                with self.assertRaises(sqlite3.OperationalError):
                    with factory.open():
                        self.fail("nested BEGIN should fail")
            with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
                connection.execute("SELECT 1")
            # Failed entry must also release its writer reservation.
            with factory.open():
                pass

    def test_clean_exit_commits_all_repository_changes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(
                Path(temp_dir) / "profiles.sqlite3"
            )
            factory = SqliteCanonicalUnitOfWorkFactory(database)

            with factory.open() as work:
                runtime = work.runtimes.upsert_runtime(_runtime("primary"))
                app_user = work.identities.create_user("Committed User")
                account = work.accounts.upsert_account(
                    _account(app_user.id, runtime.runtime_id)
                )
                target = work.targets.upsert_target(
                    _target(
                        "committed-target",
                        app_user.id,
                        account.account_id,
                    )
                )

            identities = SqliteUserIdentityRepository(database)
            accounts = SqliteAnkiAccountRepository(database)
            runtimes = SqliteAnkiRuntimeRepository(database)
            targets = SqliteStudyTargetRepository(database)

            stored_user = identities.user_by_id(app_user.id)
            stored_account = accounts.account_for_user(app_user.id)
            stored_runtime = runtimes.runtime_by_id(runtime.runtime_id)
            stored_target = targets.target_by_id(target.target_id)

        self.assertIsNotNone(stored_user)
        self.assertEqual(stored_user.display_name, "Committed User")
        self.assertIsNotNone(stored_account)
        self.assertEqual(stored_account.account_id, f"user-{app_user.id}")
        self.assertIsNotNone(stored_runtime)
        self.assertEqual(stored_runtime.display_name, "primary")
        self.assertIsNotNone(stored_target)
        self.assertEqual(stored_target.app_user_id, app_user.id)
        self.assertEqual(stored_target.anki_account_id, account.account_id)

    def test_exception_rolls_back_changes_across_repositories(self) -> None:
        with TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(
                Path(temp_dir) / "profiles.sqlite3"
            )
            factory = SqliteCanonicalUnitOfWorkFactory(database)

            with self.assertRaisesRegex(RuntimeError, "abort"):
                with factory.open() as work:
                    runtime = work.runtimes.upsert_runtime(
                        _runtime("rollback")
                    )
                    app_user = work.identities.create_user("Rolled Back")
                    account = work.accounts.upsert_account(
                        _account(app_user.id, runtime.runtime_id)
                    )
                    work.targets.upsert_target(
                        _target(
                            "rolled-back-target",
                            app_user.id,
                            account.account_id,
                        )
                    )
                    raise RuntimeError("abort")

            identities = SqliteUserIdentityRepository(database)
            accounts = SqliteAnkiAccountRepository(database)
            runtimes = SqliteAnkiRuntimeRepository(database)
            targets = SqliteStudyTargetRepository(database)

            stored_target = targets.target_by_id("rolled-back-target")
            stored_users = identities.list_users()
            stored_accounts = accounts.list_accounts(registered_only=False)
            stored_runtime = runtimes.runtime_by_id("rollback")

        self.assertEqual(stored_users, [])
        self.assertEqual(stored_accounts, [])
        self.assertIsNone(stored_runtime)
        self.assertIsNone(stored_target)


def _runtime(runtime_id: str) -> AnkiRuntime:
    return AnkiRuntime(
        runtime_id=runtime_id,
        display_name=runtime_id,
        anki_connect_url=f"http://{runtime_id}:8765",
        enabled=True,
        created_at="",
        updated_at="",
    )


def _account(app_user_id: int, runtime_id: str) -> AnkiAccount:
    return AnkiAccount(
        account_id=f"user-{app_user_id}",
        app_user_id=app_user_id,
        display_label="Account",
        anki_runtime_id=runtime_id,
        anki_profile_name=f"AnkiBuilderUser-{app_user_id}",
        registration_status="registered",
        sync_status="idle",
        last_sync_at="",
        last_sync_error="",
        registration_payload_json="{}",
        created_at="",
        updated_at="",
    )


def _target(
    target_id: str,
    app_user_id: int,
    account_id: str,
) -> StudyTarget:
    return StudyTarget(
        target_id=target_id,
        app_user_id=app_user_id,
        anki_account_id=account_id,
        display_name="Shared Transaction Target",
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        deck_name="Chinese",
        lookup_deck_name="Chinese",
        model_name="Chinese JSON Vocab+++",
        enabled=True,
        default_for_language=True,
        guild_id=None,
        channel_id=None,
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
