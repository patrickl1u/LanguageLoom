"""Tests for shared SQLite connection and migration primitives."""

from __future__ import annotations

import math
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.persistence import sqlite as subject
from anki_builder_app.persistence.sqlite import (
    Migration,
    SqliteMigrationRunner,
    connect_sqlite,
    ensure_sqlite_column,
    sqlite_table_columns,
    sqlite_table_exists,
)


class SqliteConnectionTests(unittest.TestCase):
    def test_connection_applies_shared_timeout_foreign_key_and_row_policy(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "store.sqlite3"
            with connect_sqlite(path, timeout_seconds=0.125) as connection:
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 125)
                self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                row = connection.execute("SELECT 7 AS value").fetchone()
                self.assertIsInstance(row, sqlite3.Row)
                self.assertEqual(row["value"], 7)
                self.assertEqual(connection.isolation_level, "DEFERRED")

            with connect_sqlite(path, isolation_level=None) as connection:
                self.assertIsNone(connection.isolation_level)

    def test_connection_rejects_invalid_timeouts_and_closes_after_setup_failure(self) -> None:
        for value in (0.0, -1.0, math.inf, math.nan):
            with self.subTest(value=value), self.assertRaisesRegex(
                ValueError,
                "positive and finite",
            ):
                connect_sqlite("unused.sqlite3", timeout_seconds=value)

        connection = Mock()
        connection.execute.side_effect = RuntimeError("pragma failed")
        with patch.object(subject.sqlite3, "connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "pragma failed"):
                connect_sqlite("unused.sqlite3")
        connection.close.assert_called_once_with()

    def test_column_migration_is_validated_and_idempotent(self) -> None:
        with TemporaryDirectory() as temp_dir, connect_sqlite(
            Path(temp_dir) / "practice.sqlite3"
        ) as connection:
            connection.execute("CREATE TABLE practice_items (id INTEGER PRIMARY KEY)")

            self.assertTrue(sqlite_table_exists(connection, "practice_items"))
            self.assertFalse(sqlite_table_exists(connection, "missing_items"))
            self.assertTrue(
                ensure_sqlite_column(
                    connection,
                    "practice_items",
                    "notes",
                    "TEXT NOT NULL DEFAULT ''",
                )
            )
            self.assertFalse(
                ensure_sqlite_column(
                    connection,
                    "practice_items",
                    "notes",
                    "TEXT NOT NULL DEFAULT ''",
                )
            )
            self.assertEqual(
                sqlite_table_columns(connection, "practice_items"),
                frozenset({"id", "notes"}),
            )

            for table, column in (
                ("practice-items", "notes"),
                ("practice_items", "bad column"),
            ):
                with self.subTest(table=table, column=column), self.assertRaisesRegex(
                    ValueError,
                    "name is invalid",
                ):
                    ensure_sqlite_column(connection, table, column, "TEXT")
            for definition in ("", "TEXT; DROP TABLE practice_items"):
                with self.subTest(definition=definition), self.assertRaisesRegex(
                    ValueError,
                    "one non-empty statement",
                ):
                    ensure_sqlite_column(
                        connection,
                        "practice_items",
                        "other",
                        definition,
                    )


class SqliteMigrationRunnerTests(unittest.TestCase):
    def test_existing_database_uses_base_backup_path_when_available(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE legacy_data (value TEXT NOT NULL)")

            result = SqliteMigrationRunner(
                path,
                (Migration(1, "add current data", _create_current_data),),
            ).run()

            self.assertEqual(
                result.backup_path,
                path.with_name(f"{path.name}.pre-migration-v1.bak"),
            )

    def test_existing_database_is_backed_up_before_first_migration(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE legacy_data (value TEXT NOT NULL)")
                connection.execute("INSERT INTO legacy_data VALUES ('preserved')")
            reserved_backup = path.with_name(
                f"{path.name}.pre-migration-v1.bak"
            )
            reserved_backup.write_text("do not overwrite", encoding="utf-8")
            reserved_second = reserved_backup.with_name(
                f"{reserved_backup.name}.1"
            )
            reserved_second.write_text("also do not overwrite", encoding="utf-8")

            result = SqliteMigrationRunner(
                path,
                (Migration(1, "add current data", _create_current_data),),
            ).run()

            self.assertEqual(result.applied_versions, (1,))
            self.assertIsNotNone(result.backup_path)
            assert result.backup_path is not None
            self.assertEqual(
                result.backup_path.name,
                f"{path.name}.pre-migration-v1.bak.2",
            )
            self.assertEqual(
                reserved_backup.read_text(encoding="utf-8"),
                "do not overwrite",
            )
            self.assertEqual(
                reserved_second.read_text(encoding="utf-8"),
                "also do not overwrite",
            )
            with sqlite3.connect(result.backup_path) as backup:
                self.assertEqual(
                    backup.execute("SELECT value FROM legacy_data").fetchone(),
                    ("preserved",),
                )
                self.assertIsNone(
                    backup.execute(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type = 'table' AND name = 'current_data'"
                    ).fetchone()
                )

            second = SqliteMigrationRunner(
                path,
                (Migration(1, "add current data", _create_current_data),),
            ).run()
            self.assertEqual(second.applied_versions, ())
            self.assertIsNone(second.backup_path)

    def test_new_database_applies_migrations_in_version_order_without_backup(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "new.sqlite3"
            result = SqliteMigrationRunner(
                path,
                (
                    Migration(2, "second", _create_second_data),
                    Migration(1, "first", _create_current_data),
                ),
            ).run()

            self.assertEqual(result.applied_versions, (1, 2))
            self.assertIsNone(result.backup_path)

    def test_concurrent_runners_recalculate_pending_migrations_after_lock(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "concurrent.sqlite3"
            barrier = threading.Barrier(2)

            def run_migrations():
                barrier.wait()
                return SqliteMigrationRunner(
                    path,
                    (
                        Migration(1, "first", _create_current_data),
                        Migration(2, "second", _create_second_data),
                    ),
                ).run()

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = tuple(
                    executor.map(lambda _index: run_migrations(), range(2))
                )

            self.assertEqual(
                sorted(result.applied_versions for result in results),
                [(), (1, 2)],
            )
            with sqlite3.connect(path) as connection:
                recorded = connection.execute(
                    "SELECT version, name FROM schema_migrations ORDER BY version"
                ).fetchall()
            self.assertEqual(recorded, [(1, "first"), (2, "second")])

    def test_failed_migration_rolls_back_schema_and_history(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"

            with self.assertRaisesRegex(RuntimeError, "migration failed"):
                SqliteMigrationRunner(
                    path,
                    (Migration(1, "failing migration", _failing_migration),),
                ).run()

            with sqlite3.connect(path) as connection:
                tables = {
                    str(row[0])
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            self.assertNotIn("partial_data", tables)
            self.assertNotIn("schema_migrations", tables)

    def test_recorded_migration_name_drift_and_unknown_versions_are_rejected(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(
                path,
                (Migration(1, "original name", _create_current_data),),
            ).run()

            with self.assertRaisesRegex(RuntimeError, "names do not match"):
                SqliteMigrationRunner(
                    path,
                    (Migration(1, "changed name", _create_current_data),),
                ).run()

            with sqlite3.connect(path) as connection:
                connection.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (2, 'unknown')"
                )
            with self.assertRaisesRegex(RuntimeError, r"unknown migrations: \[2\]"):
                SqliteMigrationRunner(
                    path,
                    (Migration(1, "original name", _create_current_data),),
                ).run()

    def test_migration_definitions_require_positive_unique_named_versions(self) -> None:
        invalid = (
            (Migration(0, "zero", _create_current_data),),
            (
                Migration(1, "one", _create_current_data),
                Migration(1, "duplicate", _create_second_data),
            ),
            (Migration(1, " ", _create_current_data),),
        )
        messages = ("positive", "unique", "names are required")
        for migrations, message in zip(invalid, messages, strict=True):
            with self.subTest(message=message), self.assertRaisesRegex(
                ValueError,
                message,
            ):
                SqliteMigrationRunner("unused.sqlite3", migrations)


def _create_current_data(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE current_data (value TEXT NOT NULL)")


def _create_second_data(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE second_data (value TEXT NOT NULL)")


def _failing_migration(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE partial_data (value TEXT NOT NULL)")
    raise RuntimeError("migration failed")


if __name__ == "__main__":
    unittest.main()
