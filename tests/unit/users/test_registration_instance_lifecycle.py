"""Tests for registration-instance lifecycle migration."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner
from anki_builder_app.users.schema import USER_MIGRATIONS


class RegistrationInstanceLifecycleMigrationTests(unittest.TestCase):
    def test_queue_upgrade_backfills_one_live_session_and_control(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:29]).run()
            with sqlite3.connect(path) as connection:
                user_id = int(connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                ).lastrowid)
                _insert_instance(connection, "registration-1")
                _insert_session(
                    connection, "session-1", user_id, "registration-1",
                )
                connection.execute(
                    "UPDATE web_registration_instances "
                    "SET lifecycle_status = 'reserved', reserved_session_id = ? "
                    "WHERE id = ?",
                    ("session-1", "registration-1"),
                )

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                admission = connection.execute(
                    "SELECT app_user_id, status, instance_id, session_id "
                    "FROM web_registration_admissions"
                ).fetchone()
                paused = connection.execute(
                    "SELECT paused FROM onboarding_admission_control "
                    "WHERE singleton = 1"
                ).fetchone()

        self.assertEqual(result.applied_versions, tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 30))
        self.assertEqual(
            admission,
            (user_id, "signing_in", "registration-1", "session-1"),
        )
        self.assertEqual(paused, (0,))

    def test_queue_upgrade_expires_and_quarantines_conflicting_sessions(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:29]).run()
            with sqlite3.connect(path) as connection:
                user_id = int(connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                ).lastrowid)
                for suffix in ("1", "2"):
                    instance_id = f"registration-{suffix}"
                    session_id = f"session-{suffix}"
                    _insert_instance(connection, instance_id)
                    _insert_session(
                        connection, session_id, user_id, instance_id,
                    )
                    connection.execute(
                        "UPDATE web_registration_instances "
                        "SET lifecycle_status = 'reserved', reserved_session_id = ? "
                        "WHERE id = ?",
                        (session_id, instance_id),
                    )

            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                statuses = tuple(connection.execute(
                    "SELECT status FROM web_registration_sessions ORDER BY id"
                ))
                instances = tuple(connection.execute(
                    "SELECT lifecycle_status, cleanup_error "
                    "FROM web_registration_instances ORDER BY id"
                ))
                admissions = int(connection.execute(
                    "SELECT COUNT(*) FROM web_registration_admissions"
                ).fetchone()[0])

        self.assertEqual(statuses, (("expired",), ("expired",)))
        self.assertEqual(admissions, 0)
        self.assertEqual(
            instances,
            (
                (
                    "cleanup_required",
                    "conflicting registration sessions quarantined during queue upgrade",
                ),
                (
                    "cleanup_required",
                    "conflicting registration sessions quarantined during queue upgrade",
                ),
            ),
        )

    def test_existing_active_session_is_backfilled_as_reserved(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:14]).run()
            with sqlite3.connect(path) as connection:
                user = connection.execute(
                    "INSERT INTO app_users (display_name) VALUES ('Owner')"
                )
                connection.execute(
                    """
                    INSERT INTO web_registration_instances (
                        id, anki_connect_url, vnc_host, vnc_port,
                        created_at, updated_at
                    ) VALUES ('registration-1', 'http://anki:8765', 'vnc', 5900,
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """
                )
                connection.execute(
                    """
                    INSERT INTO web_registration_sessions (
                        id, web_session_id, app_user_id, instance_id,
                        token_hash, status, started_at, last_seen_at
                    ) VALUES ('session-1', 'browser', ?, 'registration-1',
                              'token', 'active', CURRENT_TIMESTAMP,
                              CURRENT_TIMESTAMP)
                    """,
                    (int(user.lastrowid),),
                )

            result = SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                row = connection.execute(
                    """
                    SELECT lifecycle_status, reserved_session_id,
                           cleanup_claim_token, cleanup_claimed_at, cleanup_error
                    FROM web_registration_instances
                    WHERE id = 'registration-1'
                    """
                ).fetchone()

        self.assertEqual(
            result.applied_versions,
            tuple(migration.version for migration in USER_MIGRATIONS if migration.version >= 15),
        )
        self.assertEqual(row, ("reserved", "session-1", "", "", ""))

    def test_existing_unreserved_instance_requires_one_initial_reset(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "profiles.sqlite3"
            SqliteMigrationRunner(path, USER_MIGRATIONS[:14]).run()
            with sqlite3.connect(path) as connection:
                connection.execute(
                    """
                    INSERT INTO web_registration_instances (
                        id, anki_connect_url, vnc_host, vnc_port,
                        created_at, updated_at
                    ) VALUES ('registration-1', 'http://anki:8765', 'vnc', 5900,
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """
                )

            SqliteMigrationRunner(path, USER_MIGRATIONS).run()
            with sqlite3.connect(path) as connection:
                row = connection.execute(
                    """
                    SELECT lifecycle_status, cleanup_error
                    FROM web_registration_instances
                    WHERE id = 'registration-1'
                    """
                ).fetchone()

        self.assertEqual(
            row,
            ("cleanup_required", "initial lifecycle cleanup required"),
        )


def _insert_instance(connection: sqlite3.Connection, instance_id: str) -> None:
    connection.execute(
        """
        INSERT INTO web_registration_instances (
            id, anki_connect_url, vnc_host, vnc_port, created_at, updated_at
        ) VALUES (?, 'http://anki:8765', 'vnc', 5900,
                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
        (instance_id,),
    )


def _insert_session(
    connection: sqlite3.Connection,
    session_id: str,
    app_user_id: int,
    instance_id: str,
) -> None:
    connection.execute(
        """
        INSERT INTO web_registration_sessions (
            id, web_session_id, app_user_id, instance_id,
            token_hash, status, started_at, last_seen_at
        ) VALUES (?, ?, ?, ?, 'token', 'active',
                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
        (session_id, f"browser-{session_id}", app_user_id, instance_id),
    )


if __name__ == "__main__":
    unittest.main()
