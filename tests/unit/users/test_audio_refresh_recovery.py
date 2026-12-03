"""Known additive schema rollback retains canonical state and cancels replay."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.deck_content.mutation_results import (
    MutationIdentity,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncOutcome,
    PreWriteSyncState,
    armed_mutation,
    pending_mutation,
)
from anki_builder_app.audio_refresh.models import AudioRefreshLeaseLostError
from anki_builder_app.persistence.sqlite import SqliteMigrationRunner, connect_sqlite
from anki_builder_app.user_sync.repository import SqliteAnkiUserSyncQueueRepository
from anki_builder_app.users.audio_refresh_recovery import (
    PREFIX,
    TABLES,
    project_schema_37_to_36,
)
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.schema import USER_MIGRATIONS
from tests.helpers.audio_refresh import refresh_fixture_for_users
from tests.helpers.canonical_users import canonical_user_adapters_for_database

IDENTITY = {
    "retained_source_sha": "a" * 40,
    "retained_runtime_digest": "sha256:" + "b" * 64,
}


def project(path: Path, operation: str = "test-restore"):
    return project_schema_37_to_36(
        path, operation_id=operation, required_migrations=USER_MIGRATIONS[:37], **IDENTITY
    )


def seed(path: Path):
    migrations = SqliteMigrationRunner(path, USER_MIGRATIONS[:37]).run()
    users = canonical_user_adapters_for_database(RuntimeDatabase(path, migrations))
    fixture = refresh_fixture_for_users(users)
    job = fixture.start()
    with closing(connect_sqlite(path)) as connection, connection:
        connection.execute(
            "UPDATE audio_refresh_jobs SET state='running',lease_token='lost-worker',lease_expires_at='2099-01-01' WHERE id=?",
            (job.id,),
        )
        connection.execute(
            "INSERT INTO audio_refresh_items(job_id,note_id,generation_state) VALUES (?,1,'pending')",
            (job.id,),
        )
        connection.execute(
            "INSERT INTO audio_refresh_items(job_id,note_id,generation_state,mutation_id,planned_result_json,sync_state) VALUES (?,2,'running','canonical-uncertain','{\"updated\":1}','unknown')",
            (job.id,),
        )
        connection.execute(
            "INSERT INTO audio_refresh_items(job_id,note_id,generation_state,mutation_id,updated_clips,sync_state) VALUES (?,3,'completed','canonical-committed',2,'synchronized')",
            (job.id,),
        )
        values = (
            job.snapshot.app_user_id,
            job.snapshot.profile_id,
            job.snapshot.account_id,
        )
        connection.execute(
            "INSERT INTO audio_refresh_recordings VALUES (?,?,?,3,'word','generated','recipe','voice','field','media','request','canonical-committed')",
            values,
        )
        connection.execute(
            "INSERT INTO audio_refresh_manual_guards VALUES (?,?,?,3,'example','manual','','','field','','','manual-mutation')",
            values,
        )
    sync_job = SqliteAnkiUserSyncQueueRepository(fixture.users.database).enqueue(
        app_user_id=job.snapshot.app_user_id
    )
    with fixture.users.unit_of_work.open() as work:
        for mutation_id, factory, sync in (
            ("canonical-uncertain", armed_mutation, PostWriteSyncState.PENDING),
            ("canonical-committed", pending_mutation, PostWriteSyncState.SYNCHRONIZED),
        ):
            outcome = factory(
                MutationIdentity(mutation_id),
                pre_sync=PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED),
            )
            outcome = replace(
                outcome, sync=PostWriteSyncOutcome(sync, sync_job_id=sync_job.id)
            )
            work.mutation_outcomes.record(
                outcome,
                app_user_id=job.snapshot.app_user_id,
                operation_name="audio_refresh",
                sync_job_id=sync_job.id,
            )
    return fixture, job


def canonical_snapshot(path: Path):
    with closing(connect_sqlite(path)) as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'audio_refresh_%' AND name NOT LIKE 'recovery_audio_refresh_%' AND name<>'schema_migrations'"
            )
        ]
        return {
            table: [
                tuple(row)
                for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
            ]
            for table in tables
        }


class AudioRefreshRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)

    def test_roundtrip_preserves_canonical_data_provenance_and_uncertain_writes(self):
        path = self.tmp_path / "users.sqlite"
        _, job = seed(path)
        before = canonical_snapshot(path)
        assert len(before["anki_mutation_outcomes"]) == 2
        assert len(before["anki_user_sync_queue"]) == 1
        with self.assertRaisesRegex(RuntimeError, "unknown migrations"):
            SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        receipt = project(path)
        assert receipt["archived_counts"] == dict(
            zip(TABLES, (1, 3, 1, 1), strict=True)
        )
        assert canonical_snapshot(path) == before
        assert project(path)["replayed"] is True
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        with closing(connect_sqlite(path)) as connection:
            assert (
                connection.execute(
                    "SELECT max(version) FROM schema_migrations"
                ).fetchone()[0]
                == 36
            )
            for table in TABLES:
                assert not list(
                    connection.execute(f"PRAGMA foreign_key_list({PREFIX}{table})")
                )
        SqliteMigrationRunner(path, USER_MIGRATIONS[:37]).run()
        assert canonical_snapshot(path) == before
        with closing(connect_sqlite(path)) as connection:
            row = connection.execute(
                "SELECT * FROM audio_refresh_jobs WHERE id=?", (job.id,)
            ).fetchone()
            assert row["state"] == "cancelled"
            assert row["cancel_requested"] == 1
            assert row["reason_code"] == "retained_runtime_restore"
            assert (
                row["lease_token"]
                == row["lease_expires_at"]
                == row["not_before_at"]
                == ""
            )
            items = connection.execute(
                "SELECT * FROM audio_refresh_items ORDER BY note_id"
            ).fetchall()
            assert [row["generation_state"] for row in items] == [
                "cancelled",
                "uncertain",
                "completed",
            ]
            assert items[1]["mutation_id"] == "canonical-uncertain"
            assert items[1]["planned_result_json"] == '{"updated":1}'
            assert items[2]["updated_clips"] == 2
            assert (
                connection.execute(
                    "SELECT origin FROM audio_refresh_recordings"
                ).fetchone()[0]
                == "generated"
            )
            assert (
                connection.execute(
                    "SELECT origin FROM audio_refresh_manual_guards"
                ).fetchone()[0]
                == "manual"
            )
        with self.assertRaisesRegex(RuntimeError, "lifecycle"):
            project(path)
        assert (
            project(path, "second-restore")["archived_counts"]
            == receipt["archived_counts"]
        )
        RuntimeDatabase.initialize(path)

    def test_deleted_owners_do_not_reappear_on_reupgrade(self):
        for delete in ("profile", "user"):
            with self.subTest(delete=delete):
                path = self.tmp_path / (delete + ".sqlite")
                _, job = seed(path)
                project(path)
                with closing(connect_sqlite(path)) as connection, connection:
                    if delete == "profile":
                        connection.execute(
                            "DELETE FROM study_targets WHERE target_id=?",
                            (job.snapshot.profile_id,),
                        )
                    else:
                        connection.execute(
                            "DELETE FROM app_users WHERE id=?",
                            (job.snapshot.app_user_id,),
                        )
                RuntimeDatabase.initialize(path)
                with closing(connect_sqlite(path)) as connection:
                    for table in TABLES:
                        assert (
                            connection.execute(
                                f"SELECT count(*) FROM {table}"
                            ).fetchone()[0]
                            == 0
                        )
                        assert (
                            connection.execute(
                                f"SELECT count(*) FROM {PREFIX}{table}"
                            ).fetchone()[0]
                            > 0
                        )

    def test_cascade_removes_claim_and_all_feature_rows(self):
        for delete in ("profile", "user"):
            with self.subTest(delete=delete):
                path = self.tmp_path / (delete + ".sqlite")
                fixture, job = seed(path)
                with closing(connect_sqlite(path)) as connection, connection:
                    connection.execute(
                        "UPDATE audio_refresh_jobs SET state='queued',lease_token='',lease_expires_at=''"
                    )
                    connection.execute(
                        "UPDATE audio_refresh_items SET generation_state='pending',mutation_id='',sync_state='not_required'"
                    )
                claim = fixture.repository.claim_next()
                assert claim is not None
                with closing(connect_sqlite(path)) as connection, connection:
                    if delete == "profile":
                        connection.execute(
                            "DELETE FROM study_targets WHERE target_id=?",
                            (job.snapshot.profile_id,),
                        )
                    else:
                        connection.execute(
                            "DELETE FROM app_users WHERE id=?",
                            (job.snapshot.app_user_id,),
                        )
                with self.assertRaises(AudioRefreshLeaseLostError):
                    fixture.repository.assert_claim(claim)
                with closing(connect_sqlite(path)) as connection:
                    for table in TABLES:
                        assert (
                            connection.execute(
                                f"SELECT count(*) FROM {table}"
                            ).fetchone()[0]
                            == 0
                        )

    def test_unrecognized_schema_fails_without_mutation(self):
        for change in ("unknown", "name", "column", "index", "trigger", "foreign-key"):
            with self.subTest(change=change):
                path = self.tmp_path / (change + ".sqlite")
                seed(path)
                with closing(connect_sqlite(path)) as connection, connection:
                    if change == "unknown":
                        connection.execute(
                            "INSERT INTO schema_migrations(version,name) VALUES(38,'unknown')"
                        )
                    elif change == "name":
                        connection.execute(
                            "UPDATE schema_migrations SET name='changed' WHERE version=37"
                        )
                    elif change == "column":
                        connection.execute(
                            "ALTER TABLE audio_refresh_jobs ADD COLUMN unexpected TEXT"
                        )
                    elif change == "index":
                        connection.execute("DROP INDEX uq_audio_refresh_global_claim")
                    elif change == "trigger":
                        connection.execute(
                            "CREATE TRIGGER changed AFTER INSERT ON audio_refresh_jobs BEGIN SELECT 1; END"
                        )
                    else:
                        connection.execute("PRAGMA foreign_keys=OFF")
                        connection.execute(
                            "INSERT INTO audio_refresh_items(job_id,note_id) VALUES ('missing-job',99)"
                        )
                with closing(connect_sqlite(path)) as connection:
                    before = "\n".join(connection.iterdump())
                with self.assertRaises(RuntimeError):
                    project(path)
                with closing(connect_sqlite(path)) as connection:
                    assert "\n".join(connection.iterdump()) == before

    def test_empty_database_roundtrip(self):
        path = self.tmp_path / "users.sqlite"
        SqliteMigrationRunner(path, USER_MIGRATIONS[:37]).run()
        assert set(project(path)["archived_counts"].values()) == {0}
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        RuntimeDatabase.initialize(path)

    def test_transaction_failure_leaves_no_projection_or_archives(self):
        path = self.tmp_path / "users.sqlite"
        seed(path)
        with closing(connect_sqlite(path)) as connection:
            before = "\n".join(connection.iterdump())
        with patch(
            "anki_builder_app.users.audio_refresh_recovery._validate_projected",
            side_effect=RuntimeError("interrupted"),
        ):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                project(path)
        with closing(connect_sqlite(path)) as connection:
            assert "\n".join(connection.iterdump()) == before
        project(path)

    def test_replay_rejects_changed_binding_and_archive_count(self):
        path = self.tmp_path / "users.sqlite"
        seed(path)
        project(path)
        with self.assertRaisesRegex(RuntimeError, "identity"):
            project_schema_37_to_36(
                path,
                operation_id="test-restore",
                required_migrations=USER_MIGRATIONS[:37],
                **{**IDENTITY, "retained_source_sha": "c" * 40},
            )
        with closing(connect_sqlite(path)) as connection, connection:
            connection.execute(
                f"DELETE FROM {PREFIX}audio_refresh_items WHERE note_id=1"
            )
        with self.assertRaisesRegex(RuntimeError, "count"):
            project(path)

    def test_archive_content_tampering_blocks_replay_and_reupgrade(self):
        path = self.tmp_path / "users.sqlite"
        seed(path)
        project(path)
        with closing(connect_sqlite(path)) as connection, connection:
            connection.execute(
                f"UPDATE {PREFIX}audio_refresh_items SET mutation_id='changed' WHERE note_id=2"
            )
        with self.assertRaisesRegex(RuntimeError, "archive identity"):
            project(path)
        with self.assertRaisesRegex(RuntimeError, "archive identity"):
            RuntimeDatabase.initialize(path)
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        with closing(connect_sqlite(path)) as connection:
            assert (
                connection.execute(
                    "SELECT count(*) FROM sqlite_master WHERE name='audio_refresh_jobs'"
                ).fetchone()[0]
                == 0
            )

    def test_archive_schema_tampering_blocks_projection(self):
        path = self.tmp_path / "users.sqlite"
        seed(path)
        project(path)
        with closing(connect_sqlite(path)) as connection, connection:
            connection.execute(
                f"ALTER TABLE {PREFIX}audio_refresh_jobs ADD COLUMN unexpected TEXT"
            )
        with self.assertRaisesRegex(RuntimeError, "archive schema"):
            project(path)


    def test_terminal_history_stays_terminal_without_claims(self):
        for state in ("completed", "completed_with_errors", "cancelled"):
            with self.subTest(state=state):
                path = self.tmp_path / (state + ".sqlite")
                fixture, job = seed(path)
                with closing(connect_sqlite(path)) as connection, connection:
                    connection.execute(
                        "UPDATE audio_refresh_jobs SET state=?,cancel_requested=?",
                        (state, int(state == "cancelled")),
                    )
                    connection.execute(
                        "UPDATE audio_refresh_items SET generation_state='completed',sync_state='synchronized',mutation_id='' "
                    )
                project(path)
                RuntimeDatabase.initialize(path)
                restored = fixture.repository.get_job(job.id)
                assert restored.state == state
                assert fixture.repository.claim_next() is None

    def test_already_compatible_schema36_is_read_only_noop(self):
        path = self.tmp_path / "users.sqlite"
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        with closing(connect_sqlite(path)) as connection:
            before = "\n".join(connection.iterdump())
        receipt = project(path)
        assert receipt["from_schema"] == receipt["to_schema"] == 36
        assert receipt["outcome"] == "already_compatible"
        assert set(receipt["archived_counts"].values()) == {0}
        with closing(connect_sqlite(path)) as connection:
            assert "\n".join(connection.iterdump()) == before
        assert project(path) == receipt

    def test_schema36_with_live_feature_table_is_rejected(self):
        path = self.tmp_path / "users.sqlite"
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        with closing(connect_sqlite(path)) as connection, connection:
            connection.execute("CREATE TABLE audio_refresh_jobs (id TEXT)")
        with self.assertRaisesRegex(RuntimeError, "unexpected feature"):
            project(path)

    def test_malformed_archive_receipt_blocks_without_mutation(self):
        import json

        path = self.tmp_path / "users.sqlite"
        seed(path)
        project(path)
        with closing(connect_sqlite(path)) as connection, connection:
            raw = connection.execute(
                f"SELECT receipt_json FROM {PREFIX}operations"
            ).fetchone()[0]
            receipt = json.loads(raw)
            receipt["archived_counts"] = {"app_users": 1}
            connection.execute(
                f"UPDATE {PREFIX}operations SET receipt_json=?", (json.dumps(receipt),)
            )
            before = "\n".join(connection.iterdump())
        with self.assertRaisesRegex(RuntimeError, "invalid.*receipt"):
            project(path)
        with closing(connect_sqlite(path)) as connection:
            assert "\n".join(connection.iterdump()) == before
