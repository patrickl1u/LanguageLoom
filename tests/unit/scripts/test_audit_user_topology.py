"""Tests for content-free canonical user topology inspection."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from anki_builder_app.users.database import RuntimeDatabase
from scripts.audit_user_topology import (
    compare_user_topologies,
    inspect_user_topology,
    main,
)


class AuditUserTopologyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.key = b"k" * 32

    def test_inspection_is_stable_and_contains_no_identifiers(self) -> None:
        database = self._database("runtime.sqlite3")
        self._seed_user(database, subject="12345", target_id="private-target")

        first = inspect_user_topology(database, key=self.key)
        second = inspect_user_topology(database, key=self.key)
        encoded = str(first.public_document())

        self.assertEqual(first.public_document(), second.public_document())
        self.assertEqual(first.counts["users"], 1)
        self.assertEqual(first.counts["accounts"], 1)
        self.assertNotIn("12345", encoded)
        self.assertNotIn("private-target", encoded)

    def test_compare_detects_replacement_when_counts_are_unchanged(self) -> None:
        before = self._database("before.sqlite3")
        after = self._database("after.sqlite3")
        self._seed_user(before, subject="12345", target_id="target")
        self._seed_user(after, subject="67890", target_id="target")

        result = compare_user_topologies(before, after, key=self.key)

        self.assertEqual(
            result["counts"],
            {
                "added_users": 1,
                "changed_users": 0,
                "removed_users": 1,
                "unchanged_users": 0,
            },
        )

    def test_identical_topology_reports_unchanged_without_private_leaves(self) -> None:
        database = self._database("runtime.sqlite3")
        self._seed_user(database, subject="12345", target_id="target")

        result = compare_user_topologies(database, database, key=self.key)

        self.assertTrue(result["topology_unchanged"])
        self.assertTrue(result["routing_unchanged"])
        self.assertTrue(result["target_unchanged"])
        self.assertEqual(result["counts"]["unchanged_users"], 1)
        self.assertNotIn("leaves", str(result))

    def test_compare_detects_routing_and_selection_changes(self) -> None:
        before = self._database("before.sqlite3")
        after = self._database("after.sqlite3")
        self._seed_user(before, subject="12345", target_id="target-a")
        self._seed_user(after, subject="12345", target_id="target-b")

        result = compare_user_topologies(before, after, key=self.key)

        self.assertEqual(result["counts"]["changed_users"], 1)
        self.assertFalse(result["topology_unchanged"])
        self.assertNotEqual(
            result["before"]["target_sha256"],
            result["after"]["target_sha256"],
        )

    def test_rejects_foreign_key_damage(self) -> None:
        database = self._database("broken.sqlite3")
        with sqlite3.connect(database) as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(
                "INSERT INTO study_target_selections (app_user_id, target_id) "
                "VALUES (999, 'missing')"
            )
            connection.commit()

        with self.assertRaisesRegex(RuntimeError, "foreign-key violations"):
            inspect_user_topology(database, key=self.key)

    def test_includes_unowned_accounts_and_system_targets(self) -> None:
        before = self._database("before.sqlite3")
        after = self._database("after.sqlite3")
        for database, target_id in (
            (before, "system-a"),
            (after, "system-b"),
        ):
            with sqlite3.connect(database) as connection:
                connection.execute(
                    """
                    INSERT INTO anki_accounts (
                        account_id, display_label, anki_runtime_id,
                        anki_profile_name, registration_status
                    ) VALUES ('system', 'System', 'primary', 'System', 'registered')
                    """
                )
                connection.execute(
                    """
                    INSERT INTO study_targets (
                        target_id, anki_account_id, display_name,
                        source_language, target_language, language_pack_id,
                        card_template_id, deck_name, model_name,
                        enabled, default_for_language
                    ) VALUES (?, 'system', 'System', 'en', 'zh', 'chinese',
                              'chinese-vocab-v1', 'Deck', 'Model', 1, 1)
                    """,
                    (target_id,),
                )
                connection.commit()

        first = inspect_user_topology(before, key=self.key)
        comparison = compare_user_topologies(before, after, key=self.key)

        self.assertEqual(first.counts["accounts_without_user"], 1)
        self.assertEqual(first.counts["system_targets"], 1)
        self.assertNotEqual(
            comparison["before"]["target_sha256"],
            comparison["after"]["target_sha256"],
        )
        self.assertFalse(comparison["topology_unchanged"])

    def test_system_target_is_a_valid_selection_for_an_owned_user(self) -> None:
        database = self._database("system-selection.sqlite3")
        self._seed_user(database, subject="12345", target_id="owned-target")
        with sqlite3.connect(database) as connection:
            connection.execute(
                """
                INSERT INTO anki_accounts (
                    account_id, display_label, anki_runtime_id,
                    anki_profile_name, registration_status
                ) VALUES (
                    'system', 'System', 'primary', 'System', 'registered'
                )
                """
            )
            connection.execute(
                """
                INSERT INTO study_targets (
                    target_id, anki_account_id, display_name,
                    source_language, target_language, language_pack_id,
                    card_template_id, deck_name, model_name,
                    enabled, default_for_language
                ) VALUES (
                    'system-target', 'system', 'System', 'en', 'zh',
                    'chinese', 'chinese-vocab-v1', 'Shared', 'Model', 1, 1
                )
                """
            )
            connection.execute(
                "UPDATE study_target_selections SET target_id = 'system-target'"
            )
            connection.commit()

        inspection = inspect_user_topology(database, key=self.key)

        self.assertEqual(inspection.counts["target_account_owner_mismatches"], 0)
        self.assertEqual(
            inspection.counts["selection_target_owner_mismatches"],
            0,
        )

    def test_cross_user_target_selection_is_an_ownership_mismatch(self) -> None:
        database = self._database("cross-user-selection.sqlite3")
        self._seed_user(database, subject="12345", target_id="target-a")
        self._seed_user(database, subject="67890", target_id="target-b")
        with sqlite3.connect(database) as connection:
            first_user = int(
                connection.execute(
                    """
                    SELECT app_user_id
                    FROM external_identities
                    WHERE provider_subject = '12345'
                    """
                ).fetchone()[0]
            )
            connection.execute(
                """
                UPDATE study_target_selections
                SET target_id = 'target-b'
                WHERE app_user_id = ?
                """,
                (first_user,),
            )
            connection.commit()

        inspection = inspect_user_topology(database, key=self.key)

        self.assertEqual(inspection.counts["target_account_owner_mismatches"], 0)
        self.assertEqual(
            inspection.counts["selection_target_owner_mismatches"],
            1,
        )

    def test_runtime_operational_fields_are_in_the_routing_digest(self) -> None:
        baseline = self._database("runtime-baseline.sqlite3")
        self._seed_user(baseline, subject="12345", target_id="target")
        cases = (
            ("anki_connect_url", "http://private-runtime.invalid:8765"),
            ("display_name", "Private runtime label"),
            ("enabled", 0),
        )
        for index, (column, value) in enumerate(cases):
            with self.subTest(column=column):
                after = self.root / f"runtime-after-{index}.sqlite3"
                shutil.copy2(baseline, after)
                with sqlite3.connect(after) as connection:
                    connection.execute(
                        f"UPDATE anki_runtimes SET {column} = ? "
                        "WHERE runtime_id = 'primary'",
                        (value,),
                    )
                    connection.commit()

                comparison = compare_user_topologies(baseline, after, key=self.key)

                self.assertFalse(comparison["routing_unchanged"])
                self.assertFalse(comparison["topology_unchanged"])

    def test_account_sync_state_and_payload_are_in_the_routing_digest(self) -> None:
        baseline = self._database("account-baseline.sqlite3")
        self._seed_user(baseline, subject="12345", target_id="target")
        cases = (
            ("sync_status", "private-pending-state"),
            ("registration_payload_json", '{"privateSyncKey":"secret"}'),
        )
        for index, (column, value) in enumerate(cases):
            with self.subTest(column=column):
                after = self.root / f"account-after-{index}.sqlite3"
                shutil.copy2(baseline, after)
                with sqlite3.connect(after) as connection:
                    connection.execute(
                        f"UPDATE anki_accounts SET {column} = ?",
                        (value,),
                    )
                    connection.commit()

                comparison = compare_user_topologies(baseline, after, key=self.key)

                self.assertFalse(comparison["routing_unchanged"])
                self.assertFalse(comparison["topology_unchanged"])
                self.assertNotIn(value, str(comparison))

    def test_all_behavior_bearing_target_fields_are_in_the_digest(self) -> None:
        baseline = self._database("target-baseline.sqlite3")
        self._seed_user(baseline, subject="12345", target_id="target")
        cases = (
            ("display_name", "Private target label"),
            ("source_language", "fr"),
            ("target_language", "yue"),
            ("language_pack_id", "cantonese"),
            ("card_template_id", "different-template"),
            ("deck_name", "Private::Deck"),
            ("lookup_deck_name", "Private::Lookup"),
            ("model_name", "Private Model"),
            ("enabled", 0),
            ("default_for_language", 0),
            ("guild_id", "111"),
            ("channel_id", "222"),
        )
        for index, (column, value) in enumerate(cases):
            with self.subTest(column=column):
                after = self.root / f"target-after-{index}.sqlite3"
                shutil.copy2(baseline, after)
                with sqlite3.connect(after) as connection:
                    connection.execute(
                        f"UPDATE study_targets SET {column} = ?",
                        (value,),
                    )
                    connection.commit()

                comparison = compare_user_topologies(baseline, after, key=self.key)

                self.assertFalse(comparison["target_unchanged"])
                self.assertFalse(comparison["topology_unchanged"])

    def test_cli_rejects_group_readable_key_file(self) -> None:
        database = self._database("runtime.sqlite3")
        key_file = self.root / "topology.key"
        key_file.write_bytes(self.key)
        key_file.chmod(0o640)

        with self.assertRaisesRegex(PermissionError, "group or others"):
            main(
                [
                    "inspect",
                    "--database",
                    str(database),
                    "--key-file",
                    str(key_file),
                ]
            )

    def test_cli_prints_only_the_public_document(self) -> None:
        database = self._database("runtime.sqlite3")
        self._seed_user(database, subject="12345", target_id="private-target")
        key_file = self.root / "topology.key"
        key_file.write_bytes(self.key)
        key_file.chmod(0o600)
        output = StringIO()

        with redirect_stdout(output):
            result = main(
                [
                    "inspect",
                    "--database",
                    str(database),
                    "--key-file",
                    str(key_file),
                ]
            )

        self.assertEqual(result, 0)
        self.assertNotIn("12345", output.getvalue())
        self.assertNotIn("private-target", output.getvalue())
        self.assertNotIn("leaves", output.getvalue())

    def _database(self, name: str) -> Path:
        path = self.root / name
        RuntimeDatabase.initialize(path)
        return path

    @staticmethod
    def _seed_user(path: Path, *, subject: str, target_id: str) -> None:
        with sqlite3.connect(path) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            cursor = connection.execute(
                "INSERT INTO app_users (display_name) VALUES ('User')"
            )
            app_user_id = cursor.lastrowid
            assert app_user_id is not None
            account_id = f"user-{app_user_id}"
            connection.execute(
                """
                INSERT INTO external_identities (
                    app_user_id, provider, provider_subject
                ) VALUES (?, 'discord', ?)
                """,
                (app_user_id, subject),
            )
            connection.execute(
                """
                INSERT INTO anki_accounts (
                    account_id, app_user_id, display_label,
                    anki_runtime_id, anki_profile_name,
                    registration_status, sync_status
                ) VALUES (?, ?, 'User', 'primary', ?, 'registered', 'succeeded')
                """,
                (account_id, app_user_id, f"AnkiBuilderUser-{subject}"),
            )
            connection.execute(
                """
                INSERT INTO study_targets (
                    target_id, app_user_id, anki_account_id, display_name,
                    source_language, target_language, language_pack_id,
                    card_template_id, deck_name, model_name,
                    enabled, default_for_language
                ) VALUES (?, ?, ?, 'Target', 'en', 'zh', 'chinese',
                          'chinese-vocab-v1', 'Deck', 'Model', 1, 1)
                """,
                (target_id, app_user_id, account_id),
            )
            connection.execute(
                "INSERT INTO study_target_selections (app_user_id, target_id) "
                "VALUES (?, ?)",
                (app_user_id, target_id),
            )
            connection.commit()


if __name__ == "__main__":
    unittest.main()
