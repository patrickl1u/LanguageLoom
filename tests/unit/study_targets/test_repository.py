"""Tests for canonical study-target persistence."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.study_targets.repository import (
    SqliteStudyTargetRepository,
)
from anki_builder_app.users import AnkiAccount, AnkiRuntime
from tests.helpers.canonical_users import canonical_user_adapters


class SqliteStudyTargetRepositoryTests(unittest.TestCase):
    def test_default_replacement_and_deletion_preserve_language_invariants(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            targets = SqliteStudyTargetRepository(users.database)
            app_user, account = _configured_user(users, "Owner")
            first = targets.upsert_target(
                _target("first", app_user.id, account.account_id, default=True)
            )
            second = targets.upsert_target(
                _target("second", app_user.id, account.account_id, default=True)
            )

            stored_targets = targets.targets_for_user(app_user.id)
            self.assertEqual(
                {target.target_id for target in stored_targets},
                {first.target_id, second.target_id},
            )
            self.assertEqual(
                [
                    target.target_id
                    for target in stored_targets
                    if target.default_for_language
                ],
                [second.target_id],
            )

            targets.select_target(app_user.id, second.target_id)
            targets.delete_targets((second.target_id,))

            replacement = targets.target_by_id(first.target_id)
            selected = targets.selected_target(app_user.id)

        self.assertIsNotNone(replacement)
        self.assertTrue(replacement.default_for_language)
        self.assertIsNone(selected)

    def test_target_upsert_cannot_change_its_owner_or_account(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            targets = SqliteStudyTargetRepository(users.database)
            owner, owner_account = _configured_user(users, "Owner")
            other, other_account = _configured_user(users, "Other")
            target = targets.upsert_target(
                _target(
                    "owned",
                    owner.id,
                    owner_account.account_id,
                    default=True,
                )
            )

            with self.assertRaisesRegex(
                PermissionError,
                "ownership cannot be changed",
            ):
                targets.upsert_target(
                    replace(
                        target,
                        app_user_id=other.id,
                        anki_account_id=other_account.account_id,
                    )
                )

            stored = targets.target_by_id(target.target_id)
            targets.select_target(owner.id, target.target_id)
            selected = targets.selected_target(owner.id)

        self.assertIsNotNone(stored)
        self.assertEqual(stored.app_user_id, owner.id)
        self.assertEqual(stored.anki_account_id, owner_account.account_id)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.target_id, target.target_id)

    def test_selection_rejects_missing_and_foreign_targets_but_accepts_system(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            targets = SqliteStudyTargetRepository(users.database)
            user, _account_for_user = _configured_user(users, "Alice")
            other, other_account = _configured_user(users, "Bob")
            system_account = users.accounts.upsert_account(
                _account("account-system", None, "System")
            )
            targets.upsert_target(
                _target(
                    "other-target",
                    other.id,
                    other_account.account_id,
                    default=False,
                )
            )
            targets.upsert_target(
                _target(
                    "system-target",
                    None,
                    system_account.account_id,
                    default=True,
                )
            )
            targets.upsert_target(
                _target(
                    "system-reading",
                    None,
                    system_account.account_id,
                    default=True,
                )
            )

            with self.assertRaisesRegex(LookupError, "not found"):
                targets.select_target(user.id, "missing")
            with self.assertRaisesRegex(PermissionError, "not available"):
                targets.select_target(user.id, "other-target")
            targets.select_target(user.id, "system-target")

            selected = targets.selected_target(user.id)
            system_target = targets.target_by_id("system-target")
            system_reading = targets.target_by_id("system-reading")

        self.assertIsNotNone(selected)
        self.assertEqual(selected.target_id, "system-target")
        self.assertIsNotNone(system_target)
        self.assertFalse(system_target.default_for_language)
        self.assertIsNotNone(system_reading)
        self.assertTrue(system_reading.default_for_language)


def _configured_user(users, display_name: str):
    runtime = users.runtimes.runtime_by_id("primary")
    if runtime is None:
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
    app_user = users.identities.create_user(display_name)
    account = users.accounts.upsert_account(
        _account(f"user-{app_user.id}", app_user.id, display_name)
    )
    return app_user, account


def _account(
    account_id: str,
    app_user_id: int | None,
    display_name: str,
) -> AnkiAccount:
    return AnkiAccount(
        account_id=account_id,
        app_user_id=app_user_id,
        display_label=display_name,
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


def _target(
    target_id: str,
    app_user_id: int | None,
    account_id: str,
    *,
    default: bool,
) -> StudyTarget:
    return StudyTarget(
        target_id=target_id,
        app_user_id=app_user_id,
        anki_account_id=account_id,
        display_name=target_id.title(),
        source_language="en",
        target_language="zh",
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        deck_name=target_id.title(),
        lookup_deck_name="",
        model_name="Chinese JSON Vocab",
        enabled=True,
        default_for_language=default,
        guild_id=None,
        channel_id=None,
        created_at="",
        updated_at="",
    )


if __name__ == "__main__":
    unittest.main()
