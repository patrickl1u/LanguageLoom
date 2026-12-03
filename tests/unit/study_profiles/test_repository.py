"""Tests for canonical study-profile persistence."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from anki_builder_app.study_profiles.models import (
    DEFAULT_CARD_TEMPLATE_ID,
    DEFAULT_LANGUAGE_PACK_ID,
    StudyProfile,
)
from tests.helpers.canonical_users import canonical_user_adapters


class CanonicalStudyProfileRepositoryTests(unittest.TestCase):
    def test_example_difficulty_is_owned_per_chinese_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            first = replace(_owned_profile("first"), example_difficulty="beginner")
            second = _owned_profile("second")
            repository.upsert_profile(first)
            repository.upsert_profile(second)

            changed = repository.set_example_difficulty_for_user(123, "first", "advanced")

            self.assertEqual(changed.example_difficulty, "advanced")
            self.assertEqual(repository.profile_by_id("second").example_difficulty, "advanced")
            with self.assertRaises(PermissionError):
                repository.set_example_difficulty_for_user(456, "first", "beginner")
            with self.assertRaises(ValueError):
                repository.set_example_difficulty_for_user(123, "first", "invalid")

    def test_disabled_target_cannot_resolve_an_explicit_old_profile_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = users.profile_repository()
            profile = _owned_profile("retired-target")
            repository.upsert_profile(profile)
            target = users.targets.target_by_id(profile.profile_id)
            users.targets.upsert_target(replace(target, enabled=False))

            self.assertIsNone(repository.profile_by_id(profile.profile_id))
            self.assertIsNotNone(users.targets.target_by_id(profile.profile_id))
            with self.assertRaisesRegex(PermissionError, "new target ID"):
                repository.upsert_profile(profile)
            self.assertFalse(users.targets.target_by_id(profile.profile_id).enabled)

    def test_persists_system_and_user_profiles_separately(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="chinese-a",
                    display_name="Chinese A",
                    anki_runtime_id="primary",
                    deck_name="Chinese::A",
                    model_name="Chinese Model",
                    lookup_deck_name="Chinese",
                    is_default=True,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="chinese-b",
                    display_name="Chinese B",
                    anki_runtime_id="primary",
                    deck_name="Chinese::B",
                    model_name="Chinese Model",
                    owner_user_id=123,
                )
            )

            system_profile = repository.default_profile(
                StudyProfile(
                    profile_id="configured-fallback",
                    display_name="Configured fallback",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Fallback",
                    model_name="Chinese Model",
                    is_default=True,
                )
            )
            user_profile = repository.profile_by_id("chinese-b")

        self.assertIsNotNone(system_profile)
        self.assertEqual(system_profile.profile_id, "chinese-a")
        self.assertEqual(system_profile.lookup_deck_name, "Chinese")
        self.assertIsNotNone(user_profile)
        self.assertEqual(user_profile.deck_name, "Chinese::B")
        self.assertEqual(user_profile.owner_user_id, 123)

    def test_account_write_failure_rolls_back_new_user_and_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            repository = users.profile_repository()
            _install_insert_failure(
                path,
                table="anki_accounts",
                trigger="fail_anki_account_insert",
                message="forced account write failure",
            )

            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "forced account write failure",
            ):
                repository.upsert_profile(_owned_profile("account-failure"))

            self.assertIsNone(
                users.identities.user_for_identity("discord", "123")
            )
            self.assertEqual(users.identities.list_users(), [])
            self.assertEqual(
                users.accounts.list_accounts(registered_only=False),
                [],
            )
            self.assertEqual(
                users.targets.list_targets(include_disabled=True),
                [],
            )
            self.assertIsNone(repository.profile_by_id("account-failure"))

    def test_target_write_failure_rolls_back_new_user_and_account(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            repository = users.profile_repository()
            _install_insert_failure(
                path,
                table="study_targets",
                trigger="fail_study_target_insert",
                message="forced target write failure",
            )

            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "forced target write failure",
            ):
                repository.upsert_profile(_owned_profile("target-failure"))

            self.assertIsNone(
                users.identities.user_for_identity("discord", "123")
            )
            self.assertEqual(users.identities.list_users(), [])
            self.assertEqual(
                users.accounts.list_accounts(registered_only=False),
                [],
            )
            self.assertEqual(
                users.targets.list_targets(include_disabled=True),
                [],
            )
            self.assertIsNone(repository.profile_by_id("target-failure"))

    def test_rejects_profile_id_owner_collisions_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = users.profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="owned-target",
                    display_name="Alice",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Alice",
                    model_name="Japanese JSON Vocab",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    target_language="ja",
                    owner_user_id=123,
                )
            )

            with self.assertRaisesRegex(PermissionError, "cannot be changed"):
                repository.upsert_profile(
                    StudyProfile(
                        profile_id="owned-target",
                        display_name="Bob",
                        anki_runtime_id="primary",
                        deck_name="Japanese::Bob",
                        model_name="Japanese JSON Vocab",
                        language_pack_id="japanese",
                        card_template_id="japanese-vocab-v1",
                        target_language="ja",
                        owner_user_id=456,
                    )
                )

            target = users.targets.target_by_id("owned-target")
            unexpected_user = users.identities.user_for_identity("discord", "456")

        self.assertIsNone(unexpected_user)
        self.assertEqual(target.deck_name, "Japanese::Alice")

    def test_rejects_claiming_a_system_target_for_a_user(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = users.profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="system-target",
                    display_name="System",
                    anki_runtime_id="primary",
                    deck_name="Chinese",
                    model_name="Chinese JSON Vocab+++",
                )
            )

            with self.assertRaisesRegex(PermissionError, "cannot be changed"):
                repository.upsert_profile(
                    StudyProfile(
                        profile_id="system-target",
                        display_name="Collision",
                        anki_runtime_id="primary",
                        deck_name="Chinese",
                        model_name="Chinese JSON Vocab+++",
                        owner_user_id=123,
                    )
                )

            target = users.targets.target_by_id("system-target")

        self.assertIsNone(target.app_user_id)

    def test_orphaned_owned_target_is_never_projected_as_shared(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            repository = users.profile_repository()
            repository.upsert_profile(_owned_profile("orphaned-target"))
            app_user = users.identities.user_for_identity("discord", "123")
            assert app_user is not None
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "DELETE FROM external_identities WHERE app_user_id = ?",
                    (app_user.id,),
                )

            visible_profiles = repository.list_profiles()
            scoped_profiles = repository.profiles_for_app_user(app_user.id)
            with self.assertRaisesRegex(
                RuntimeError,
                "study target owner identity is missing",
            ):
                repository.profile_by_id("orphaned-target")

        self.assertEqual(visible_profiles, [])
        self.assertEqual(
            [profile.profile_id for profile in scoped_profiles],
            ["orphaned-target"],
        )
        self.assertIsNone(scoped_profiles[0].owner_user_id)

    def test_cross_user_account_binding_fails_closed_in_every_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            users = canonical_user_adapters(path)
            repository = users.profile_repository()
            repository.upsert_profile(_owned_profile("first-target"))
            repository.upsert_profile(
                replace(
                    _owned_profile("second-target"),
                    owner_user_id=456,
                )
            )
            first_user = users.identities.user_for_identity("discord", "123")
            second_user = users.identities.user_for_identity("discord", "456")
            assert first_user is not None
            assert second_user is not None
            second_account = users.accounts.account_for_user(second_user.id)
            assert second_account is not None
            with sqlite3.connect(path) as connection:
                connection.execute(
                    """
                    UPDATE study_targets
                    SET anki_account_id = ?
                    WHERE target_id = 'first-target'
                    """,
                    (second_account.account_id,),
                )

            with self.assertRaisesRegex(PermissionError, "account owner"):
                repository.profile_by_id("first-target")
            with self.assertRaisesRegex(PermissionError, "app-user scope"):
                repository.profiles_for_app_user(first_user.id)

    def test_does_not_rewrite_decks_after_migrations_complete(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            repository = canonical_user_adapters(path).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="legacy-ja",
                    display_name="Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Discord Additions",
                    model_name="Japanese JSON Vocab",
                    lookup_deck_name="Japanese::Discord Additions",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="custom-ja",
                    display_name="Custom Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Custom",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )

            reopened = canonical_user_adapters(path).profile_repository()
            legacy = reopened.profile_by_id("legacy-ja")
            custom = reopened.profile_by_id("custom-ja")

        self.assertIsNotNone(legacy)
        self.assertEqual(legacy.deck_name, "Japanese::Discord Additions")
        self.assertEqual(legacy.lookup_deck_name, "Japanese::Discord Additions")
        self.assertIsNotNone(custom)
        self.assertEqual(custom.deck_name, "Japanese::Custom")

    def test_migrates_legacy_profiles_without_lookup_deck_column(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"

            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """
                    CREATE TABLE study_profiles (
                        profile_id TEXT PRIMARY KEY,
                        display_name TEXT NOT NULL,
                        anki_connect_url TEXT NOT NULL,
                        deck_name TEXT NOT NULL,
                        model_name TEXT NOT NULL,
                        source_language TEXT NOT NULL,
                        target_language TEXT NOT NULL,
                        language_pack_id TEXT NOT NULL,
                        card_template_id TEXT NOT NULL,
                        owner_user_id TEXT,
                        guild_id TEXT,
                        channel_id TEXT,
                        is_default INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO study_profiles (
                        profile_id,
                        display_name,
                        anki_connect_url,
                        deck_name,
                        model_name,
                        source_language,
                        target_language,
                        language_pack_id,
                        card_template_id,
                        is_default
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "old-profile",
                        "Old Profile",
                        "http://anki-old:8765",
                        "Chinese::Old",
                        "Chinese Model",
                        "en",
                        "zh",
                        DEFAULT_LANGUAGE_PACK_ID,
                        DEFAULT_CARD_TEMPLATE_ID,
                        1,
                    ),
                )
                connection.commit()
            finally:
                connection.close()

            repository = canonical_user_adapters(path).profile_repository()
            profile = repository.profile_by_id("old-profile")

        self.assertIsNotNone(profile)
        self.assertEqual(profile.lookup_deck_name, "")
        self.assertEqual(profile.resolved_lookup_deck_name, "Chinese::Old")

    def test_clearing_user_selection_removes_selected_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="selected",
                    display_name="Selected",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Selected",
                    model_name="Chinese Model",
                )
            )
            repository.select_profile_for_user(123, "selected")

            repository.clear_profile_selection_for_user(123)

            self.assertIsNone(repository.selected_profile_for_user(123))

    def test_same_language_profiles_preserve_one_explicit_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="web-123-japanese",
                    display_name="Default Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Default",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.upsert_profile(
                StudyProfile(
                    profile_id="custom-japanese",
                    display_name="Custom Japanese",
                    anki_runtime_id="primary",
                    deck_name="Japanese::Custom",
                    model_name="Japanese JSON Vocab",
                    source_language="en",
                    target_language="ja",
                    language_pack_id="japanese",
                    card_template_id="japanese-vocab-v1",
                    owner_user_id=123,
                )
            )
            repository.set_default_profile_for_user_language(123, "custom-japanese")

            profiles = repository.profiles_for_user_language(123, "japanese")

        self.assertEqual(
            {profile.profile_id for profile in profiles},
            {"web-123-japanese", "custom-japanese"},
        )
        defaults = [profile.profile_id for profile in profiles if profile.is_default]
        self.assertEqual(defaults, ["custom-japanese"])

    def test_select_profile_rejects_missing_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = canonical_user_adapters(
                Path(temp_dir) / "profiles.sqlite3"
            ).profile_repository()

            with self.assertRaisesRegex(LookupError, "study profile not found"):
                repository.select_profile_for_user(123, "missing")

    def test_select_profile_rejects_another_users_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = users.profile_repository()
            repository.upsert_profile(
                StudyProfile(
                    profile_id="other-user",
                    display_name="Other User",
                    anki_runtime_id="primary",
                    deck_name="Chinese::Other",
                    model_name="Chinese Model",
                    owner_user_id=999,
                )
            )

            with self.assertRaisesRegex(PermissionError, "not available"):
                repository.select_profile_for_user(123, "other-user")

            self.assertIsNone(repository.selected_profile_for_user(123))
            self.assertIsNone(
                users.identities.user_for_identity("discord", "123")
            )
            owner = users.identities.user_for_identity("discord", "999")
            self.assertIsNotNone(owner)
            self.assertEqual(users.identities.list_users(), [owner])

    def test_profile_routing_rejects_operation_owned_account_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            repository = users.profile_repository()
            repository.upsert_profile(_owned_profile("first"))
            repository.upsert_profile(_owned_profile("second"))
            repository.select_profile_for_user(123, "first")
            app_user = users.identities.user_for_identity("discord", "123")
            assert app_user is not None
            account = users.accounts.account_for_user(app_user.id)
            assert account is not None
            users.accounts.upsert_account(
                replace(
                    account,
                    registration_status="maintenance",
                    sync_status="maintenance:profile_recovery:test",
                )
            )

            for operation in (
                lambda: repository.select_profile_for_user(123, "second"),
                lambda: repository.clear_profile_selection_for_user(123),
                lambda: repository.set_default_profile_for_user_language(
                    123,
                    "second",
                ),
            ):
                with self.subTest(operation=operation), self.assertRaisesRegex(
                    PermissionError,
                    "account lifecycle operation",
                ):
                    operation()

            selected = repository.selected_profile_for_user(123)

        self.assertIsNotNone(selected)
        self.assertEqual(selected.profile_id, "first")


def _owned_profile(profile_id: str) -> StudyProfile:
    return StudyProfile(
        profile_id=profile_id,
        display_name="Owned Profile",
        anki_runtime_id="primary",
        deck_name="Chinese::Owned",
        model_name="Chinese Model",
        owner_user_id=123,
    )


def _install_insert_failure(
    path: Path,
    *,
    table: str,
    trigger: str,
    message: str,
) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute(
            f"""
            CREATE TRIGGER {trigger}
            BEFORE INSERT ON {table}
            BEGIN
                SELECT RAISE(ABORT, '{message}');
            END
            """
        )


if __name__ == "__main__":
    unittest.main()
