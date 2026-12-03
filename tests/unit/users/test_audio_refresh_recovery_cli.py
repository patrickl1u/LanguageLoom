"""The real recovery command composes canonical migrations and sanitizes failures."""

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.persistence.sqlite import SqliteMigrationRunner, connect_sqlite
from anki_builder_app.users.database import RuntimeDatabase
from anki_builder_app.users.schema import USER_MIGRATIONS

IDENTITY = {"retained_source_sha": "a" * 40, "retained_runtime_digest": "sha256:" + "b" * 64}


class AudioRefreshRecoveryCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp_path = Path(self.enterContext(TemporaryDirectory()))

    def test_success_projects_with_the_canonical_ledger(self):
        path = self.tmp_path / "runtime.sqlite"
        SqliteMigrationRunner(path, USER_MIGRATIONS[:37]).run()
        result = subprocess.run([
            sys.executable, "-m", "anki_builder_app.users.audio_refresh_recovery_cli",
            "--database", str(path), "--operation-id", "cli-success",
            "--retained-source-sha", IDENTITY["retained_source_sha"],
            "--retained-runtime-digest", IDENTITY["retained_runtime_digest"],
        ], text=True, capture_output=True, check=False)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        report = json.loads(result.stdout)
        self.assertEqual((report["from_schema"], report["to_schema"], report["outcome"]), (37, 36, "projected"))
        SqliteMigrationRunner(path, USER_MIGRATIONS[:36]).run()
        with closing(connect_sqlite(path)) as connection:
            self.assertEqual(connection.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 36)

    def test_cli_refuses_a_newer_schema_without_changing_the_database(self):
        path = self.tmp_path / "newer.sqlite"
        RuntimeDatabase.initialize(path)
        with closing(connect_sqlite(path)) as connection:
            before = tuple(connection.iterdump())

        result = subprocess.run([
            sys.executable, "-m", "anki_builder_app.users.audio_refresh_recovery_cli",
            "--database", str(path), "--operation-id", "cli-newer",
            "--retained-source-sha", IDENTITY["retained_source_sha"],
            "--retained-runtime-digest", IDENTITY["retained_runtime_digest"],
        ], text=True, capture_output=True, check=False)

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(result.stderr)["code"], "schema_rollback_failed")
        with closing(connect_sqlite(path)) as connection:
            self.assertEqual(tuple(connection.iterdump()), before)

    def test_cli_failure_is_content_free(self):
        import subprocess
        import sys

        path = self.tmp_path / "private-user-sensitive-file.sqlite"
        path.write_bytes(b"private-content-not-a-database")
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "anki_builder_app.users.audio_refresh_recovery_cli",
                "--database",
                str(path),
                "--operation-id",
                "cli-failure",
                "--retained-source-sha",
                IDENTITY["retained_source_sha"],
                "--retained-runtime-digest",
                IDENTITY["retained_runtime_digest"],
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 1
        assert result.stdout == ""
        assert "private" not in result.stderr
        assert "Traceback" not in result.stderr
        import json

        report = json.loads(result.stderr)
        assert report == {
            "schema_version": 1,
            "phase": "schema_rollback",
            "exception_class": "DatabaseError",
            "code": "schema_rollback_failed",
        }
