"""Tests for configured Anki-runtime persistence."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.users import AnkiAccount, AnkiRuntime
from tests.helpers.canonical_users import canonical_user_adapters


class SqliteAnkiRuntimeRepositoryTests(unittest.TestCase):
    def test_configured_endpoint_cannot_be_reassigned(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            users.runtimes.configure_runtime(
                _runtime("primary", "http://anki:8765", display_name="Primary")
            )

            with self.assertRaisesRegex(
                ValueError,
                "already assigned",
            ):
                users.runtimes.configure_runtime(
                    _runtime(
                        "secondary",
                        "http://anki:8765",
                        display_name="Secondary",
                    )
                )

            self.assertIsNone(users.runtimes.runtime_by_id("secondary"))
            self.assertEqual(
                users.runtimes.runtime_by_id("primary").anki_connect_url,
                "http://anki:8765",
            )

    def test_configuration_replaces_migration_owned_runtime_atomically(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            legacy = users.runtimes.upsert_runtime(
                _runtime(
                    "runtime-1",
                    "http://anki:8765",
                    display_name="Imported Runtime",
                )
            )
            app_user = users.identities.create_user("Migrated")
            account = users.accounts.upsert_account(
                _account(app_user.id, legacy.runtime_id)
            )

            configured = users.runtimes.configure_runtime(
                _runtime("primary", "http://anki:8765", display_name="Primary")
            )

            migrated_account = users.accounts.account_by_id(account.account_id)
            self.assertEqual(configured.runtime_id, "primary")
            self.assertIsNone(users.runtimes.runtime_by_id(legacy.runtime_id))
            self.assertEqual(migrated_account.anki_runtime_id, "primary")

    def test_disabled_runtimes_are_hidden_by_default(self) -> None:
        with TemporaryDirectory() as temp_dir:
            users = canonical_user_adapters(Path(temp_dir) / "profiles.sqlite3")
            enabled = users.runtimes.upsert_runtime(
                _runtime("primary", "http://anki:8765", display_name="Primary")
            )
            users.runtimes.upsert_runtime(
                replace(
                    _runtime(
                        "disabled",
                        "http://anki-disabled:8765",
                        display_name="Disabled",
                    ),
                    enabled=False,
                )
            )

            self.assertEqual(users.runtimes.list_runtimes(), [enabled])
            self.assertEqual(
                {runtime.runtime_id for runtime in users.runtimes.list_runtimes(
                    include_disabled=True
                )},
                {"disabled", "primary"},
            )


def _runtime(
    runtime_id: str,
    url: str,
    *,
    display_name: str,
) -> AnkiRuntime:
    return AnkiRuntime(
        runtime_id=runtime_id,
        display_name=display_name,
        anki_connect_url=url,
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


if __name__ == "__main__":
    unittest.main()
