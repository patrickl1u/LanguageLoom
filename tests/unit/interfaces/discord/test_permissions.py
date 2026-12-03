"""Tests for Discord request permission policies."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace

from tests.helpers.canonical_users import canonical_user_adapters
from anki_builder_app.users import AnkiAccount

from anki_builder_app.composition import DiscordRequestContext
from anki_builder_app.interfaces.discord.permissions import AnkiAccessPolicy
from anki_builder_app.interfaces.anki_write_errors import AnkiConnectionNotReadyError
from anki_builder_app.study_profiles.models import StudyProfile


class AnkiAccessPolicyTests(unittest.TestCase):
    """Verify add-card write authorization behavior."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.users = canonical_user_adapters(Path(directory.name) / "profiles.sqlite3")
        user = self.users.identities.ensure_user_for_identity("discord", "123", "Owner")
        self.account = self.users.accounts.upsert_account(AnkiAccount(
            account_id="owner", app_user_id=user.id, display_label="Owner",
            anki_runtime_id="primary", anki_profile_name="OwnerProfile",
            registration_status="registered", sync_status="succeeded",
            last_sync_at="", last_sync_error="", registration_payload_json="{}",
            created_at="", updated_at="",
        ))

    def test_unready_writes_are_rejected_but_read_access_and_repaired_account_work(self):
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)
        for changes in ({"registration_status": "syncing"}, {"registration_status": "unregistered"}):
            with self.subTest(changes=changes):
                self.users.accounts.upsert_account(replace(self.account, **changes))
                with self.assertRaisesRegex(AnkiConnectionNotReadyError, "Nothing was saved"):
                    policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())
                policy.ensure_can_access(context=DiscordRequestContext(user_id=123), profile=_profile())
        self.users.accounts.upsert_account(self.account)
        policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())

    def test_blocked_projection_does_not_bypass_admission_or_clear_the_fence(self):
        blocked = replace(self.account, sync_status="blocked", last_sync_error="armed intent")
        self.users.accounts.upsert_account(blocked)
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)

        policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())

        account = self.users.accounts.account_for_user(self.account.app_user_id)
        self.assertEqual(account.sync_status, "blocked")
        self.assertEqual(account.last_sync_error, "armed intent")

    def test_blocked_account_does_not_bypass_required_users(self):
        self.users.accounts.upsert_account(replace(self.account, sync_status="blocked"))
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts, frozenset({999}))
        with self.assertRaisesRegex(PermissionError, "not allowed"):
            policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())

    def test_empty_required_users_allows_profile_write(self) -> None:
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)

        policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())

    def test_preview_binding_changes_only_with_account_credentials_or_study_target(self) -> None:
        account = replace(self.account, registration_payload_json='{"syncKey":"synthetic-key","hostNum":4}')
        self.users.accounts.upsert_account(account)
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)
        context = DiscordRequestContext(user_id=123)
        binding = policy.preview_binding(context=context, profile=_profile())
        self.assertNotIn("synthetic-key", binding)
        self.assertEqual(len(binding), 64)
        self.users.accounts.upsert_account(replace(account, sync_status="syncing", updated_at="later"))
        self.assertEqual(policy.preview_binding(context=context, profile=_profile()), binding)
        for changes in (
            {"anki_profile_name": "OtherProfile"},
            {"registration_payload_json": '{"syncKey":"other-key","hostNum":4}'},
        ):
            with self.subTest(changes=changes):
                self.users.accounts.upsert_account(replace(account, **changes))
                self.assertNotEqual(policy.preview_binding(context=context, profile=_profile()), binding)
        self.users.accounts.upsert_account(account)
        for changes in ({"anki_runtime_id": "secondary"}, {"deck_name": "OtherDeck"}, {"model_name": "OtherModel"}):
            with self.subTest(changes=changes):
                self.assertNotEqual(policy.preview_binding(context=context, profile=replace(_profile(), **changes)), binding)

    def test_required_users_allow_listed_user(self) -> None:
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts, frozenset({123}))

        policy.ensure_can_write(context=DiscordRequestContext(user_id=123), profile=_profile())

    def test_required_users_reject_unlisted_user(self) -> None:
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts, frozenset({123}))

        with self.assertRaisesRegex(PermissionError, "belongs to another user"):
            policy.ensure_can_write(context=DiscordRequestContext(user_id=999), profile=_profile())

    def test_missing_user_id_is_not_a_write_context(self) -> None:
        policy = AnkiAccessPolicy(self.users.identities, self.users.accounts)

        with self.assertRaisesRegex(ValueError, "requires a Discord user id"):
            policy.ensure_can_write(context=DiscordRequestContext(), profile=_profile())


def _profile() -> StudyProfile:
    return StudyProfile(
        profile_id="profile-a",
        display_name="Profile A",
        anki_runtime_id="primary",
        deck_name="Chinese::Profile A",
        model_name="Chinese JSON Vocab+++",
        owner_user_id=123,
    )


if __name__ == "__main__":
    unittest.main()
