"""Tests for the canonical SQLite audit-event store."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.helpers.audit_events import read_persisted_audit_events

from anki_builder_app.observability.audit import AuditContext
from anki_builder_app.observability.audit_store import SqliteAuditEventStore
from anki_builder_app.persistence.unit_of_work import (
    SqliteCanonicalUnitOfWorkFactory,
)
from anki_builder_app.users.database import RuntimeDatabase


class AuditEventStoreTests(unittest.TestCase):
    def test_standalone_store_commits_json_safe_details(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(
                Path(temp_dir) / "profiles.sqlite3"
            )
            store = SqliteAuditEventStore(database)

            store.record(
                "card.updated",
                context=AuditContext(
                    operation_id="operation-a",
                    profile_id="profile-a",
                    actor_user_id=1,
                    subject_user_id=4,
                    guild_id=2,
                    channel_id=3,
                ),
                details={
                    "path": Path("media/file.mp3"),
                    "values": {"ids": {3, 1}},
                },
            )
            events = read_persisted_audit_events(
                database.path,
                operation_id="operation-a",
                event_type="card.updated",
            )

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event.event_type, "card.updated")
        self.assertEqual(event.profile_id, "profile-a")
        self.assertEqual(event.actor_user_id, 1)
        self.assertEqual(event.subject_user_id, 4)
        self.assertEqual(event.details["path"], "media/file.mp3")
        self.assertEqual(sorted(event.details["values"]["ids"]), [1, 3])

    def test_unit_of_work_rolls_back_audit_with_failed_state_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(
                Path(temp_dir) / "profiles.sqlite3"
            )
            factory = SqliteCanonicalUnitOfWorkFactory(database)

            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with factory.open() as work:
                    work.identities.create_user("Transient")
                    work.audit.record(
                        "user.created",
                        context=AuditContext(operation_id="rolled-back"),
                    )
                    raise RuntimeError("rollback")

            self.assertEqual(
                read_persisted_audit_events(
                    database.path,
                    operation_id="rolled-back",
                ),
                (),
            )
            with database.connect() as connection:
                count = connection.execute(
                    "SELECT COUNT(*) FROM app_users"
                ).fetchone()[0]

        self.assertEqual(count, 0)

    def test_event_requires_operation_id_and_supported_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = RuntimeDatabase.initialize(
                Path(temp_dir) / "profiles.sqlite3"
            )
            store = SqliteAuditEventStore(database)

            with self.assertRaisesRegex(ValueError, "operation id"):
                store.record("test", context=AuditContext(operation_id=""))
            with self.assertRaisesRegex(ValueError, "outcome"):
                store.record(
                    "test",
                    context=AuditContext(operation_id="operation"),
                    outcome="unknown",  # type: ignore[arg-type]
                )


if __name__ == "__main__":
    unittest.main()
