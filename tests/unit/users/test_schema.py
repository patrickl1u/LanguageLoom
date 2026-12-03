"""Tests for the immutable canonical user migration ledger."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


EXPECTED_MIGRATION_LEDGER = (
    (1, "create canonical multi-user schema"),
    (2, "migrate legacy study profiles"),
    (3, "migrate registered Anki accounts"),
    (4, "migrate sync queue ownership"),
    (5, "migrate registration session ownership"),
    (6, "retire legacy web projections"),
    (7, "create operator session audit storage"),
    (8, "add operator session csrf tokens"),
    (9, "assign accounts to stable Anki runtimes"),
    (10, "add sync queue claim leases"),
    (11, "bind accounts to Anki profile names"),
    (12, "create approved onboarding state"),
    (13, "normalize retired deck defaults"),
    (14, "create canonical audit events"),
    (15, "add registration instance cleanup lifecycle"),
    (16, "remove operator session actor identity"),
    (17, "add Anki account access modes"),
    (18, "create Anki mirror snapshots"),
    (19, "add Anki sync queue work kinds"),
    (20, "create Anki mutation outcomes"),
    (21, "create Auto-Split family mutation journal"),
    (22, "enforce one unresolved Anki mutation intent per user"),
    (23, "add durable Anki mutation postconditions"),
    (24, "create durable server-download recoveries"),
    (25, "migrate profile recovery to a dedicated destination"),
    (26, "reserve active server-download recovery destinations"),
    (27, "retain replaced Anki account bindings"),
    (28, "record successful collection sync separately"),
    (29, "fence registration VNC connections"),
    (30, "create durable registration admission queue"),
    (31, "create explicit Discord server routing"),
    (32, "preserve legacy profile channel routing"),
    (33, "preserve existing users' Chinese voice preferences"),
    (34, "preserve existing Chinese example ranking"),
    (35, "initialize independent Chinese profile preferences"),
    (36, "index sync queue reconciliation and history"),
    (37, "create durable owner-scoped audio refresh"),
    (38, "use the configured profile recovery destination"),
)


class UserMigrationLedgerTests(unittest.TestCase):
    def test_history_index_upgrade_preserves_jobs_and_reopens_without_changes(self):
        from anki_builder_app.users.database import RuntimeDatabase
        from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository

        with TemporaryDirectory() as directory:
            path = Path(directory) / "users.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:35]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("INSERT INTO app_users (id, display_name) VALUES (1, 'Owner')")
                connection.execute(
                    "INSERT INTO anki_user_sync_queue "
                    "(id, app_user_id, status, work_kind, created_at, updated_at) "
                    "VALUES ('retained', 1, 'succeeded', 'media', '2026-01-01', '2026-01-01')"
                )
                before = connection.execute("SELECT * FROM anki_user_sync_queue").fetchall()
            database = RuntimeDatabase.initialize(path)
            self.assertEqual(database.migration_result.applied_versions, (36, 37, 38))
            reopened = RuntimeDatabase.open(path)
            queue = SqliteAnkiUserSyncQueueRepository(reopened)
            self.assertTrue(queue.has_media_job_for_reconciliation(1))
            self.assertEqual([job.id for job in queue.list_jobs()], ["retained"])
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("SELECT * FROM anki_user_sync_queue").fetchall(), before)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(RuntimeDatabase.initialize(path).migration_result.applied_versions, ())

    def test_existing_target_remains_advanced_after_difficulty_migration(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:33]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("INSERT INTO app_users(id, display_name) VALUES (1, 'Owner')")
                connection.execute(
                    "INSERT INTO anki_accounts(account_id, app_user_id, anki_runtime_id, "
                    "anki_profile_name) VALUES ('account', 1, 'primary', 'Owner')"
                )
                connection.execute(
                    "INSERT INTO study_targets(target_id, app_user_id, anki_account_id, "
                    "display_name, source_language, target_language, language_pack_id, "
                    "card_template_id, deck_name, model_name) VALUES "
                    "('old', 1, 'account', 'Old', 'en', 'zh', 'chinese', "
                    "'chinese-vocab-v1', 'Deck', 'Model')"
                )
            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                saved = connection.execute(
                    "SELECT example_difficulty FROM study_targets WHERE target_id='old'"
                ).fetchone()
            self.assertEqual(saved, ("advanced",))

    def test_discord_routing_upgrade_preserves_existing_accounts(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:30]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "INSERT INTO app_users(id, display_name) VALUES (1, 'Existing')"
                )
                connection.execute("""
                    INSERT INTO anki_accounts(
                        account_id, app_user_id, anki_runtime_id,
                        anki_profile_name, registration_status, sync_status
                    ) VALUES (
                        'existing', 1, 'primary', 'ExistingProfile',
                        'registered', 'idle'
                    )
                """)
                before = connection.execute(
                    "SELECT * FROM anki_accounts"
                ).fetchall()

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()

            with sqlite3.connect(path) as connection:
                after = connection.execute(
                    "SELECT * FROM anki_accounts"
                ).fetchall()
                routes = connection.execute(
                    "SELECT * FROM discord_server_routes"
                ).fetchall()

        self.assertEqual(result.applied_versions, (31, 32, 33, 34, 35, 36, 37, 38))
        self.assertEqual(after, before)
        self.assertEqual(routes, [])

    def test_desktop_upgrade_quarantines_legacy_available_slots_without_touching_accounts(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:28]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("INSERT INTO app_users(id, display_name) VALUES (1, 'Existing')")
                connection.execute("""
                    INSERT INTO anki_accounts(account_id, app_user_id, anki_runtime_id, anki_profile_name,
                        registration_status, sync_status)
                    VALUES ('existing', 1, 'primary', 'ExistingProfile', 'registered', 'idle')
                """)
                connection.execute("""
                    INSERT INTO web_registration_instances(id, anki_connect_url, vnc_host, vnc_port,
                        lifecycle_status, created_at, updated_at)
                    VALUES ('registration-1', 'http://desktop:8765', 'desktop', 5900,
                        'available', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """)
                before = connection.execute("SELECT * FROM anki_accounts").fetchall()
            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute("SELECT * FROM anki_accounts").fetchall(), before)
                self.assertEqual(connection.execute(
                    "SELECT lifecycle_status, completed_reset_token FROM web_registration_instances"
                ).fetchone(), ("cleanup_required", ""))

    def test_success_history_upgrade_does_not_invent_success_from_old_activity(self):
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:27]).run()
            with sqlite3.connect(path) as connection:
                connection.execute("INSERT INTO app_users(id, display_name) VALUES (1, 'Existing')")
                connection.execute("""
                    INSERT INTO anki_accounts(account_id, app_user_id, anki_runtime_id, anki_profile_name,
                        registration_status, sync_status, last_sync_at)
                    VALUES ('existing', 1, 'primary', 'ExistingProfile', 'registered', 'blocked', '2026-01-01')
                """)
            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                self.assertEqual(connection.execute(
                    "SELECT sync_status,last_sync_at,last_successful_sync_at FROM anki_accounts"
                ).fetchone(), ("blocked", "2026-01-01", ""))

    def test_keeps_deployed_migration_versions_and_names_immutable(self) -> None:
        self.assertEqual(
            tuple((migration.version, migration.name) for migration in USER_MIGRATIONS),
            EXPECTED_MIGRATION_LEDGER,
        )

    def test_upgrades_database_with_deployed_production_ledger(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:16]).run()

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()

            with sqlite3.connect(path) as connection:
                recorded = tuple(
                    connection.execute(
                        """
                        SELECT version, name
                        FROM schema_migrations
                        ORDER BY version
                        """
                    )
                )
                account_columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(anki_accounts)"
                    )
                }
                mirror_table = connection.execute(
                    """
                    SELECT name FROM sqlite_master
                    WHERE type = 'table' AND name = 'anki_mirror_snapshots'
                    """
                ).fetchone()
                queue_columns = {
                    str(row[1])
                    for row in connection.execute(
                        "PRAGMA table_info(anki_user_sync_queue)"
                    )
                }
                queue_indexes = {
                    str(row[1]): int(row[2])
                    for row in connection.execute(
                        "PRAGMA index_list(anki_user_sync_queue)"
                    )
                }
                recovery_table = connection.execute(
                    """
                    SELECT name FROM sqlite_master
                    WHERE type = 'table'
                      AND name = 'anki_server_download_recoveries'
                    """
                ).fetchone()

        self.assertEqual(
            result.applied_versions,
            (17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38),
        )
        self.assertEqual(recorded, EXPECTED_MIGRATION_LEDGER)
        self.assertIn("access_mode", account_columns)
        self.assertIn("last_successful_sync_at", account_columns)
        self.assertEqual(mirror_table, ("anki_mirror_snapshots",))
        self.assertIn("work_kind", queue_columns)
        self.assertIn("not_before_at", queue_columns)
        self.assertEqual(
            queue_indexes["uq_anki_user_sync_queue_pending_kind"],
            1,
        )
        self.assertEqual(
            queue_indexes["uq_anki_user_sync_queue_running_kind"],
            1,
        )
        self.assertEqual(recovery_table, ("anki_server_download_recoveries",))

    def test_reconciles_duplicate_legacy_jobs_before_unique_indexes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:18]).run()
            with sqlite3.connect(path) as connection:
                app_user_id = int(
                    connection.execute(
                        "INSERT INTO app_users (display_name) VALUES ('Drift User')"
                    ).lastrowid
                )
                for job_id, status, created_at, lease_expires_at in (
                    ("pending-old", "pending", "2026-01-01", ""),
                    ("pending-new", "pending", "2026-01-02", ""),
                    ("running-old", "running", "2026-01-03", "2026-01-04"),
                    ("running-new", "running", "2026-01-04", "2026-01-05"),
                ):
                    connection.execute(
                        """
                        INSERT INTO anki_user_sync_queue (
                            id, app_user_id, status, attempts, max_attempts,
                            error_text, profile_count, created_at, updated_at,
                            started_at, finished_at, lease_token, lease_expires_at
                        ) VALUES (?, ?, ?, 1, 3, '', 1, ?, ?, '', '', ?, ?)
                        """,
                        (
                            job_id,
                            app_user_id,
                            status,
                            created_at,
                            created_at,
                            f"lease-{job_id}" if status == "running" else "",
                            lease_expires_at,
                        ),
                    )

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()

            with sqlite3.connect(path) as connection:
                jobs = dict(
                    connection.execute(
                        "SELECT id, status FROM anki_user_sync_queue ORDER BY id"
                    )
                )

        self.assertEqual(
            result.applied_versions,
            (19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38),
        )
        self.assertEqual(jobs["pending-old"], "pending")
        self.assertEqual(jobs["pending-new"], "superseded")
        self.assertEqual(jobs["running-old"], "superseded")
        self.assertEqual(jobs["running-new"], "running")


if __name__ == "__main__":
    unittest.main()
