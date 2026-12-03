"""Tests for the dry-run-first local Anki media recovery CLI."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.tools.recover_local_anki_media import main


class RecoverLocalAnkiMediaToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        process_probe = patch(
            "anki_builder_app.tools.recover_local_anki_media."
            "SystemAnkiProcessProbe.is_running",
            return_value=False,
        )
        process_probe.start()
        self.addCleanup(process_probe.stop)
        self.root = Path(self.temporary.name)
        self.profile = self.root / "User 1"
        self.profile.mkdir()
        (self.profile / "collection.media").mkdir()
        (self.profile / "media.trash").mkdir()
        self.content = b"missing audio"
        self.source = self.profile / "media.trash" / "missing.mp3"
        self.source.write_bytes(self.content)
        self._create_databases()
        self.sources = self.root / "sources.json"
        self.sources.write_text(
            json.dumps(
                {
                    "entries": [
                        {
                            "filename": "missing.mp3",
                            "provenance": [
                                {
                                    "container_sha256": "a" * 64,
                                    "kind": "archive_match",
                                    "label": "historical package proof",
                                }
                            ],
                            "sha256": hashlib.sha256(self.content).hexdigest(),
                            "size": len(self.content),
                            "source_path": str(self.source),
                        }
                    ],
                    "schema_version": 1,
                }
            ),
            encoding="utf-8",
        )
        self.manifest = self.root / "manifest.json"

    def test_plan_and_restore_default_to_read_only(self) -> None:
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = main(
                [
                    "plan",
                    "--profile-dir",
                    str(self.profile),
                    "--sources",
                    str(self.sources),
                    "--manifest-out",
                    str(self.manifest),
                ]
            )
        planned = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(planned["status"], "planned")
        self.assertTrue(planned["confirmation_token"].startswith("RESTORE-ANKI-MEDIA-"))
        self.assertTrue(self.manifest.is_file())

        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = main(
                [
                    "restore",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                ]
            )
        preview = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(preview["status"], "dry-run")
        self.assertEqual(preview["confirmation_token"], planned["confirmation_token"])
        self.assertFalse((self.profile / "collection.media" / "missing.mp3").exists())

    def test_apply_requires_exact_confirmation_and_writes_retryable_receipt(self) -> None:
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            main(
                [
                    "plan",
                    "--profile-dir",
                    str(self.profile),
                    "--sources",
                    str(self.sources),
                    "--manifest-out",
                    str(self.manifest),
                ]
            )
        token = json.loads(output.getvalue())["confirmation_token"]
        receipt = self.root / "receipt.json"
        retry_receipt = self.root / "retry-receipt.json"
        with (
            patch(
                "anki_builder_app.tools.recover_local_anki_media."
                "SystemAnkiProcessProbe.is_running",
                return_value=False,
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            result = main(
                [
                    "restore",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                    "--apply",
                    "--confirmation",
                    token,
                    "--receipt-out",
                    str(receipt),
                ]
            )
        applied = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["restored_count"], 1)
        self.assertEqual(json.loads(receipt.read_text(encoding="utf-8")), applied)
        self.assertEqual(self.source.read_bytes(), self.content)

        with (
            patch(
                "anki_builder_app.tools.recover_local_anki_media."
                "SystemAnkiProcessProbe.is_running",
                return_value=False,
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            main(
                [
                    "restore",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                    "--apply",
                    "--confirmation",
                    token,
                    "--receipt-out",
                    str(retry_receipt),
                ]
            )
        retried = json.loads(output.getvalue())
        self.assertEqual(retried["restored_count"], 0)
        self.assertEqual(retried["already_present_count"], 1)

    def test_evidence_outputs_must_stay_outside_the_profile(self) -> None:
        output = self.profile / "manifest.json"
        with self.assertRaises(SystemExit):
            main(
                [
                    "plan",
                    "--profile-dir",
                    str(self.profile),
                    "--sources",
                    str(self.sources),
                    "--manifest-out",
                    str(output),
                ]
            )
        self.assertFalse(output.exists())

    def test_pre_and_post_sync_audit_commands_map_to_service_stages(self) -> None:
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            main(
                [
                    "plan",
                    "--profile-dir",
                    str(self.profile),
                    "--sources",
                    str(self.sources),
                    "--manifest-out",
                    str(self.manifest),
                ]
            )
        token = json.loads(output.getvalue())["confirmation_token"]
        with (
            patch(
                "anki_builder_app.tools.recover_local_anki_media."
                "SystemAnkiProcessProbe.is_running",
                return_value=False,
            ),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            main(
                [
                    "restore",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                    "--apply",
                    "--confirmation",
                    token,
                    "--receipt-out",
                    str(self.root / "restore-receipt.json"),
                ]
            )
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = main(
                [
                    "pre-sync-audit",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                ]
            )
        self.assertEqual(result, 0)
        pre_sync = json.loads(output.getvalue())
        self.assertEqual(pre_sync["operation"], "pre-sync")
        self.assertEqual(pre_sync["predicted_additions"], ["missing.mp3"])
        self.assertEqual(pre_sync["observed_dirty_additions"], [])

        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        entry = manifest["entries"][0]
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute(
                "INSERT INTO media VALUES (?, ?, ?, ?)",
                (entry["filename"], entry["sha1"], 10, 0),
            )
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            result = main(
                [
                    "post-sync-audit",
                    "--profile-dir",
                    str(self.profile),
                    "--manifest",
                    str(self.manifest),
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["operation"], "post-sync")

    def _create_databases(self) -> None:
        with _sqlite_connection(self.profile / "collection.anki2") as connection:
            connection.execute(
                "CREATE TABLE col ("
                "id INTEGER PRIMARY KEY, crt INTEGER NOT NULL, mod INTEGER NOT NULL, "
                "scm INTEGER NOT NULL, ver INTEGER NOT NULL, dty INTEGER NOT NULL, "
                "usn INTEGER NOT NULL, ls INTEGER NOT NULL, conf TEXT NOT NULL, "
                "models TEXT NOT NULL, decks TEXT NOT NULL, dconf TEXT NOT NULL, "
                "tags TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO col VALUES (1, 1234, 1, 1, 18, 0, 0, 0, "
                "'{}', '{}', '{}', '{}', '{}')"
            )
            connection.execute(
                "CREATE TABLE notes ("
                "id INTEGER PRIMARY KEY, guid TEXT NOT NULL, mid INTEGER NOT NULL, "
                "mod INTEGER NOT NULL, usn INTEGER NOT NULL, tags TEXT NOT NULL, "
                "flds TEXT NOT NULL, sfld INTEGER NOT NULL, csum INTEGER NOT NULL, "
                "flags INTEGER NOT NULL, data TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO notes VALUES "
                "(?, 'guid', 1, 1, 0, '', ?, 'word', 0, 0, '')",
                (1, "word\x1f[sound:missing.mp3]"),
            )
            connection.execute(
                "CREATE TABLE cards ("
                "id INTEGER PRIMARY KEY, nid INTEGER NOT NULL, did INTEGER NOT NULL, "
                "ord INTEGER NOT NULL, mod INTEGER NOT NULL, usn INTEGER NOT NULL, "
                "type INTEGER NOT NULL, queue INTEGER NOT NULL, due INTEGER NOT NULL, "
                "ivl INTEGER NOT NULL, factor INTEGER NOT NULL, reps INTEGER NOT NULL, "
                "lapses INTEGER NOT NULL, left INTEGER NOT NULL, odue INTEGER NOT NULL, "
                "odid INTEGER NOT NULL, flags INTEGER NOT NULL, data TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE revlog ("
                "id INTEGER PRIMARY KEY, cid INTEGER NOT NULL, usn INTEGER NOT NULL, "
                "ease INTEGER NOT NULL, ivl INTEGER NOT NULL, lastIvl INTEGER NOT NULL, "
                "factor INTEGER NOT NULL, time INTEGER NOT NULL, type INTEGER NOT NULL)"
            )
        with _sqlite_connection(self.profile / "collection.media.db2") as connection:
            connection.execute('CREATE TABLE meta ("dirMod" INTEGER, "lastUsn" INTEGER)')
            connection.execute("INSERT INTO meta VALUES (100, 9)")
            connection.execute(
                "CREATE TABLE media ("
                "fname TEXT NOT NULL PRIMARY KEY, csum TEXT, "
                "mtime INT NOT NULL, dirty INT NOT NULL) WITHOUT ROWID"
            )
            connection.execute(
                "CREATE INDEX idx_media_dirty ON media(dirty) WHERE dirty = 1"
            )


@contextmanager
def _sqlite_connection(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
