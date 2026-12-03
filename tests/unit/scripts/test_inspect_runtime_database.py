"""Tests for the bounded runtime-database inspector."""

from __future__ import annotations

from anki_builder_app.users.schema import USER_MIGRATIONS

import sqlite3
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.users.database import RuntimeDatabase
from scripts.inspect_runtime_database import (
    TARGET_DETAIL_LIMIT,
    inspect_runtime_database,
)


class InspectRuntimeDatabaseTests(unittest.TestCase):
    def test_reports_current_canonical_target_state_without_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_root = Path(temp_dir)
            _create_database(runtime_root / "profiles.sqlite3")

            result = inspect_runtime_database(
                runtime_root=runtime_root,
                discord_user_id=120000000000000005,
                observer="web",
            )

        self.assertEqual(result["observer"], "web")
        self.assertEqual(result["onboarding_request_count"], 1)
        self.assertEqual(
            result["identity"],
            {"app_user_id": 7, "display_name": "Study User"},
        )
        self.assertEqual(result["account"]["account_id"], "user-7")
        self.assertEqual(result["account"]["anki_runtime_id"], "primary")
        self.assertEqual(
            result["account"]["anki_profile_name"],
            "AnkiBuilderUser-120000000000000005",
        )
        self.assertEqual(result["target_count"], 1)
        self.assertEqual(result["selected_target_id"], "default-chinese")
        self.assertEqual(
            result["targets"],
            [
                {
                    "target_id": "default-chinese",
                    "anki_account_id": "user-7",
                    "anki_runtime_id": "primary",
                    "deck_name": "Chinese",
                    "model_name": "Chinese JSON Vocab+++",
                    "language_pack_id": "chinese",
                    "default_for_language": 1,
                    "enabled": 1,
                }
            ],
        )
        serialized = repr(result)
        self.assertNotIn("claim-secret", serialized)
        self.assertNotIn("browser-secret", serialized)
        self.assertNotIn("sync-secret", serialized)
        self.assertEqual(result["migration_versions"], [migration.version for migration in USER_MIGRATIONS])
        self.assertEqual(result["auto_split_recovery_count"], 1)
        self.assertEqual(len(result["auto_split_recovery"]), 1)
        recovery = result["auto_split_recovery"][0]
        self.assertEqual(recovery["operation_id"], "auto-split-recovery-123")
        self.assertEqual(recovery["phase"], "recovery_required")
        self.assertEqual(recovery["error_code"], "family_cleanup_failed")
        self.assertTrue(
            recovery["operation_tag"].startswith("sense_split_operation::")
        )
        self.assertNotIn("payload_json", recovery)
        self.assertNotIn("private card text", serialized)

    def test_reports_missing_identity_without_hiding_request_count(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_root = Path(temp_dir)
            _create_database(runtime_root / "profiles.sqlite3")

            result = inspect_runtime_database(
                runtime_root=runtime_root,
                discord_user_id=999,
                observer="bot",
            )

        self.assertIsNone(result["identity"])
        self.assertIsNone(result["onboarding"])
        self.assertIsNone(result["account"])
        self.assertEqual(result["targets"], [])
        self.assertIsNone(result["selected_target_id"])
        self.assertEqual(result["onboarding_request_count"], 1)
        self.assertEqual(result["auto_split_recovery_count"], 0)
        self.assertEqual(result["auto_split_recovery"], [])

    def test_target_details_are_bounded_without_truncating_the_count(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            runtime_root = Path(temp_dir)
            database_path = runtime_root / "profiles.sqlite3"
            _create_database(database_path)
            with sqlite3.connect(database_path) as connection:
                connection.executemany(
                    """
                    INSERT INTO study_targets (
                        target_id, app_user_id, anki_account_id, display_name,
                        source_language, target_language, language_pack_id,
                        card_template_id, deck_name, model_name,
                        default_for_language, enabled
                    ) VALUES (?, 7, 'user-7', ?, 'en', 'ja', 'japanese',
                              'japanese-vocab-v1', ?, 'Model', 0, 1)
                    """,
                    (
                        (f"target-{index:03d}", f"Target {index}", f"Deck {index}")
                        for index in range(TARGET_DETAIL_LIMIT + 5)
                    ),
                )

            result = inspect_runtime_database(
                runtime_root=runtime_root,
                discord_user_id=120000000000000005,
                observer="deployment-preflight",
            )

        self.assertEqual(result["target_count"], TARGET_DETAIL_LIMIT + 6)
        self.assertEqual(len(result["targets"]), TARGET_DETAIL_LIMIT)

    def test_rejects_invalid_identity_and_observer(self) -> None:
        with self.assertRaisesRegex(ValueError, "positive"):
            inspect_runtime_database(
                runtime_root=Path("."),
                discord_user_id=0,
                observer="bot",
            )
        with self.assertRaisesRegex(ValueError, "observer"):
            inspect_runtime_database(
                runtime_root=Path("."),
                discord_user_id=1,
                observer=" ",
            )


def _create_database(path: Path) -> None:
    RuntimeDatabase.initialize(path)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            INSERT INTO app_users (id, display_name, status)
            VALUES (7, 'Study User', 'active');
            INSERT INTO external_identities (
                provider, provider_subject, app_user_id
            ) VALUES ('discord', '120000000000000005', 7);
            INSERT INTO anki_accounts (
                account_id, app_user_id, display_label,
                registration_status, sync_status, registration_payload_json,
                anki_runtime_id, anki_profile_name
            ) VALUES (
                'user-7', 7, 'Study User',
                'registered', 'idle', 'sync-secret',
                'primary', 'AnkiBuilderUser-120000000000000005'
            );
            INSERT INTO user_onboarding_requests (
                app_user_id, status, selected_language_pack_id, target_id,
                claim_token_hash, browser_session_hash, updated_at
            ) VALUES (
                7, 'requested', '', '',
                'claim-secret', 'browser-secret', '2026-07-27 12:00:00'
            );
            INSERT INTO study_targets (
                target_id, app_user_id, anki_account_id, display_name,
                source_language, target_language, language_pack_id,
                card_template_id, deck_name, model_name,
                default_for_language, enabled
            ) VALUES (
                'default-chinese', 7, 'user-7', 'Chinese',
                'en', 'zh', 'chinese', 'chinese-vocab-v1',
                'Chinese', 'Chinese JSON Vocab+++', 1, 1
            );
            INSERT INTO study_target_selections (app_user_id, target_id)
            VALUES (7, 'default-chinese');
            INSERT INTO auto_split_family_mutations (
                operation_id, app_user_id, profile_id, entrypoint,
                phase, payload_json, error_code
            ) VALUES (
                'auto-split-recovery-123', 7, 'profile', 'selective_add',
                'recovery_required', '{"private":"private card text"}',
                'family_cleanup_failed'
            );
            """
        )


if __name__ == "__main__":
    unittest.main()
