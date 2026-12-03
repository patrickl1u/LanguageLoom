"""Tests for the dedicated-destination recovery receipt migration."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class ServerDownloadRecoverySchemaTests(unittest.TestCase):
    def test_fresh_schema_has_destination_checkpoints(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:23]).run()

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()

            with sqlite3.connect(path) as connection:
                columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(anki_server_download_recoveries)"
                    )
                }
                indexes = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA index_list(anki_server_download_recoveries)"
                    )
                }

        self.assertEqual(result.applied_versions, tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 24))
        self.assertTrue(
            {
                "source_runtime_id",
                "destination_runtime_id",
                "destination_pvc_name",
                "source_inventory_sha256",
                "authorization_sha256",
                "collection_inventory_sha256",
                "media_inventory_sha256",
                "destination_prepared_at",
                "collection_downloaded_at",
                "media_pending_at",
            }.issubset(columns)
        )
        self.assertTrue(
            {
                "uq_anki_server_download_recoveries_active_destination_runtime",
                "uq_anki_server_download_recoveries_active_destination_pvc",
            }.issubset(indexes)
        )

    def test_migration_preserves_completed_legacy_receipt(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:23]).run()
            with sqlite3.connect(path) as connection:
                _create_legacy_table(connection)
                app_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Recovery User')"
                    ).lastrowid
                )
                _insert_job(connection, "legacy-job", app_user_id, status="succeeded")
                connection.execute(
                    """
                    INSERT INTO anki_server_download_recoveries (
                        sync_job_id, app_user_id, operation_id, discord_user_id,
                        maintenance_owner, account_id, runtime_id, profile_name,
                        target_id, deck_name, model_name,
                        registration_state_sha256, target_snapshot_sha256,
                        request_sha256, expected_local_note_count,
                        minimum_authoritative_card_count, phase, result_json,
                        destructive_started_at, completed_at
                    ) VALUES (
                        'legacy-job', ?, 'legacy-operation', '120000000000000005',
                        'maintenance:profile_recovery:legacy-operation',
                        'account', 'primary', 'profile', 'target', 'deck',
                        'model', ?, ?, ?, 0, 1, 'completed',
                        '{"schema_version":1}', CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP
                    )
                    """,
                    (app_user_id, "a" * 64, "b" * 64, "c" * 64),
                )
                connection.execute(
                    """
                    INSERT INTO schema_migrations (version, name)
                    VALUES (24, 'create durable server-download recoveries')
                    """
                )
                connection.commit()

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                connection.row_factory = sqlite3.Row
                row = connection.execute(
                    """
                    SELECT * FROM anki_server_download_recoveries
                    WHERE sync_job_id = 'legacy-job'
                    """
                ).fetchone()

        self.assertEqual(result.applied_versions, tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 25))
        assert row is not None
        self.assertEqual(int(row["schema_version"]), 1)
        self.assertEqual(str(row["phase"]), "completed")
        self.assertEqual(str(row["source_runtime_id"]), "primary")
        self.assertEqual(str(row["destination_pvc_name"]), "legacy-same-pvc")
        self.assertEqual(str(row["result_json"]), '{"schema_version":1}')

    def test_schema_rejects_same_runtime_destination_and_second_active_receipt(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                app_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Recovery User')"
                    ).lastrowid
                )
                _insert_job(connection, "job-1", app_user_id)
                _insert_job(connection, "job-2", app_user_id, status="failed")
                with self.assertRaises(sqlite3.IntegrityError):
                    _insert_receipt(
                        connection,
                        "job-1",
                        app_user_id,
                        operation_id="operation-wrong",
                        destination_runtime_id="primary",
                    )
                _insert_receipt(
                    connection,
                    "job-1",
                    app_user_id,
                    operation_id="operation-1",
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    _insert_receipt(
                        connection,
                        "job-2",
                        app_user_id,
                        operation_id="operation-2",
                    )

    def test_migration_preserves_existing_recovery_and_allows_another_destination(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:37]).run()
            with sqlite3.connect(path) as connection:
                first_user = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('First User')"
                    ).lastrowid
                )
                _insert_job(connection, "job-first", first_user)
                _insert_receipt(
                    connection,
                    "job-first",
                    first_user,
                    operation_id="operation-first",
                    destination_runtime_id="previous-destination",
                )
                before = connection.execute(
                    "SELECT * FROM anki_server_download_recoveries"
                ).fetchone()

            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                after = connection.execute(
                    "SELECT * FROM anki_server_download_recoveries"
                ).fetchone()
                self.assertEqual(after, before)
                second_user = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Second User')"
                    ).lastrowid
                )
                _insert_job(connection, "job-second", second_user)
                with self.assertRaisesRegex(sqlite3.IntegrityError, "destination_runtime_id"):
                    _insert_receipt(
                        connection,
                        "job-second",
                        second_user,
                        operation_id="operation-second",
                        destination_runtime_id="previous-destination",
                        destination_pvc_name="different-pvc",
                    )
                _insert_receipt(
                    connection,
                    "job-second",
                    second_user,
                    operation_id="operation-second",
                    destination_runtime_id="configured-destination",
                    destination_pvc_name="configured-pvc",
                )

    def test_v26_fails_closed_on_preexisting_cross_user_reservations(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:25]).run()
            with sqlite3.connect(path) as connection:
                first_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('First User')"
                    ).lastrowid
                )
                second_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Second User')"
                    ).lastrowid
                )
                _insert_job(connection, "job-first", first_user_id)
                _insert_job(connection, "job-second", second_user_id)
                _insert_receipt(
                    connection,
                    "job-first",
                    first_user_id,
                    operation_id="operation-first",
                )
                _insert_receipt(
                    connection,
                    "job-second",
                    second_user_id,
                    operation_id="operation-second",
                )
                connection.commit()

            with self.assertRaisesRegex(
                RuntimeError,
                r"runtime_groups=1, pvc_groups=1.*explicit disposition",
            ):
                SqliteMigrationRunner(path, USER_MIGRATIONS).run()

            with sqlite3.connect(path) as connection:
                recorded = connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = 26"
                ).fetchone()
                indexes = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA index_list(anki_server_download_recoveries)"
                    )
                }

        self.assertIsNone(recorded)
        self.assertNotIn(
            "uq_anki_server_download_recoveries_active_destination_runtime",
            indexes,
        )
        self.assertNotIn(
            "uq_anki_server_download_recoveries_active_destination_pvc",
            indexes,
        )

    def test_v26_pvc_index_independently_rejects_cross_user_reservation(
        self,
    ) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                first_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('First User')"
                    ).lastrowid
                )
                second_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Second User')"
                    ).lastrowid
                )
                _insert_job(connection, "job-first", first_user_id)
                _insert_job(connection, "job-second", second_user_id)
                _insert_receipt(
                    connection,
                    "job-first",
                    first_user_id,
                    operation_id="operation-first",
                )
                connection.execute(
                    "DROP INDEX "
                    "uq_anki_server_download_recoveries_active_destination_runtime"
                )

                with self.assertRaisesRegex(
                    sqlite3.IntegrityError,
                    "destination_pvc_name",
                ):
                    _insert_receipt(
                        connection,
                        "job-second",
                        second_user_id,
                        operation_id="operation-second",
                    )


def _insert_job(
    connection: sqlite3.Connection,
    job_id: str,
    app_user_id: int,
    *,
    status: str = "pending",
) -> None:
    connection.execute(
        """
        INSERT INTO anki_user_sync_queue (
            id, app_user_id, status, attempts, max_attempts, error_text,
            profile_count, work_kind, not_before_at, created_at, updated_at
        ) VALUES (?, ?, ?, 0, 3, '', 1, 'server_download_recovery', '',
                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
        (job_id, app_user_id, status),
    )


def _insert_receipt(
    connection: sqlite3.Connection,
    job_id: str,
    app_user_id: int,
    *,
    operation_id: str,
    destination_runtime_id: str = "recovery-destination",
    destination_pvc_name: str = "destination-pvc",
) -> None:
    connection.execute(
        """
        INSERT INTO anki_server_download_recoveries (
            sync_job_id, app_user_id, operation_id, discord_user_id,
            maintenance_owner, account_id, source_runtime_id,
            destination_runtime_id, destination_pvc_name, profile_name,
            target_id, deck_name, model_name, source_inventory_sha256,
            registration_state_sha256, target_snapshot_sha256,
            authorization_sha256, expected_local_note_count,
            minimum_authoritative_card_count, phase
        ) VALUES (?, ?, ?, '120000000000000005', ?, 'account', 'primary',
                  ?, ?, 'profile', 'target', 'deck', 'model',
                  ?, ?, ?, ?, 0, 1, 'authorized')
        """,
        (
            job_id,
            app_user_id,
            operation_id,
            f"maintenance:profile_recovery:{operation_id}",
            destination_runtime_id,
            destination_pvc_name,
            "d" * 64,
            "a" * 64,
            "b" * 64,
            "c" * 64,
        ),
    )


def _create_legacy_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE anki_server_download_recoveries (
            sync_job_id TEXT PRIMARY KEY,
            schema_version INTEGER NOT NULL DEFAULT 1,
            app_user_id INTEGER NOT NULL,
            operation_id TEXT NOT NULL UNIQUE,
            discord_user_id TEXT NOT NULL,
            maintenance_owner TEXT NOT NULL,
            account_id TEXT NOT NULL,
            runtime_id TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            target_id TEXT NOT NULL,
            deck_name TEXT NOT NULL,
            model_name TEXT NOT NULL,
            registration_state_sha256 TEXT NOT NULL,
            target_snapshot_sha256 TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            expected_local_note_count INTEGER NOT NULL,
            minimum_authoritative_card_count INTEGER NOT NULL,
            phase TEXT NOT NULL,
            result_json TEXT NOT NULL DEFAULT '',
            last_error_code TEXT NOT NULL DEFAULT '',
            last_error_type TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            destructive_started_at TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


if __name__ == "__main__":
    unittest.main()
