"""Tests for canonical multi-user models."""

from __future__ import annotations

import unittest

from anki_builder_app.users.models import (
    AnkiAccount,
    AnkiRuntime,
    AppUser,
    ExternalIdentity,
)


class UserModelTests(unittest.TestCase):
    def test_models_keep_internal_and_external_identity_separate(self) -> None:
        user = AppUser(7, "Alice", "active", "created", "updated")
        identity = ExternalIdentity(7, "discord", "123456789", "created")
        account = AnkiAccount(
            "account-7",
            7,
            "Alice Anki",
            "primary",
            "AnkiBuilderUser-123456789",
            "registered",
            "idle",
            "",
            "",
            "{}",
            "created",
            "updated",
        )
        self.assertEqual(identity.provider_subject, "123456789")
        self.assertEqual(identity.app_user_id, user.id)
        runtime = AnkiRuntime(
            "primary",
            "Primary",
            "http://anki:8765",
            True,
            "created",
            "updated",
        )
        self.assertEqual(account.anki_runtime_id, runtime.runtime_id)

    def test_account_registration_payload_preserves_non_json_text(self) -> None:
        account = AnkiAccount(
            account_id="account-1",
            app_user_id=1,
            display_label="Account",
            anki_runtime_id="primary",
            anki_profile_name="AnkiBuilderUser-1",
            registration_status="registered",
            sync_status="idle",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json="legacy opaque state",
            created_at="created",
            updated_at="updated",
        )

        self.assertEqual(account.registration_payload, "legacy opaque state")
        with self.assertRaisesRegex(ValueError, "JSON object"):
            account.required_sync_state()

    def test_account_requires_a_nonempty_sync_key_for_runtime_operations(
        self,
    ) -> None:
        account = AnkiAccount(
            account_id="account-1",
            app_user_id=1,
            display_label="Account",
            anki_runtime_id="primary",
            anki_profile_name="AnkiBuilderUser-1",
            registration_status="registered",
            sync_status="idle",
            last_sync_at="",
            last_sync_error="",
            registration_payload_json='{"hostNum":4,"syncKey":"secret"}',
            created_at="created",
            updated_at="updated",
        )

        self.assertEqual(
            account.required_sync_state(),
            {"hostNum": 4, "syncKey": "secret"},
        )

        missing_key = AnkiAccount(
            **{
                **account.__dict__,
                "registration_payload_json": '{"hostNum":4}',
            }
        )
        with self.assertRaisesRegex(ValueError, "missing syncKey"):
            missing_key.required_sync_state()


if __name__ == "__main__":
    unittest.main()
