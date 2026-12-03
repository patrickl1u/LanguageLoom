"""Tests for the bounded WAL-consistent runtime SQLite copier."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts.copy_runtime_sqlite import (
    BACKUP_TIMEOUT_SECONDS,
    MAX_SOURCE_BYTES,
    copy_anki_profile_collection,
    copy_runtime_sqlite,
    main,
)


class CopyRuntimeSqliteTests(unittest.TestCase):
    def test_copy_includes_committed_rows_still_in_source_wal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy" / "profiles.sqlite3"
            destination.parent.mkdir()
            writer = sqlite3.connect(source)
            try:
                self.assertEqual(
                    writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal"
                )
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute("CREATE TABLE values_for_test (value TEXT NOT NULL)")
                writer.commit()
                writer.execute(
                    "INSERT INTO values_for_test (value) VALUES (?)",
                    ("committed-in-wal",),
                )
                writer.commit()
                wal = source.with_name(source.name + "-wal")
                self.assertTrue(wal.is_file())
                self.assertGreater(wal.stat().st_size, 0)

                copy_runtime_sqlite(source, destination)

                self.assertEqual(
                    sqlite3.connect(destination)
                    .execute("SELECT value FROM values_for_test")
                    .fetchall(),
                    [("committed-in-wal",)],
                )
                self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            finally:
                writer.close()

    def test_copy_does_not_include_uncommitted_source_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            writer = sqlite3.connect(source)
            try:
                writer.execute("CREATE TABLE values_for_test (value TEXT NOT NULL)")
                writer.commit()
                writer.execute(
                    "INSERT INTO values_for_test (value) VALUES ('uncommitted')"
                )

                copy_runtime_sqlite(source, destination)

                with sqlite3.connect(destination) as copied:
                    self.assertEqual(
                        copied.execute(
                            "SELECT COUNT(*) FROM values_for_test"
                        ).fetchone(),
                        (0,),
                    )
            finally:
                writer.rollback()
                writer.close()

    def test_copy_accepts_read_only_source_and_never_overwrites_destination(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)
            source.chmod(0o444)

            copy_runtime_sqlite(source, destination)
            original = destination.read_bytes()

            with self.assertRaisesRegex(FileExistsError, "overwrite"):
                copy_runtime_sqlite(source, destination)
            self.assertEqual(destination.read_bytes(), original)

    def test_rejects_symlinked_or_non_regular_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            source_link = root / "source-link.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)
            source_link.symlink_to(source)

            with self.assertRaisesRegex(ValueError, "non-symlink"):
                copy_runtime_sqlite(source_link, destination)
            with self.assertRaisesRegex(ValueError, "regular"):
                copy_runtime_sqlite(root, destination)

    def test_rejects_symlinked_destination_directory_or_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            actual = root / "actual"
            actual.mkdir()
            linked = root / "linked"
            linked.symlink_to(actual, target_is_directory=True)
            _database(source)

            with self.assertRaisesRegex(ValueError, "unsafe"):
                copy_runtime_sqlite(source, linked / "copy.sqlite3")

            destination_link = root / "copy.sqlite3"
            destination_link.symlink_to(actual / "missing.sqlite3")
            with self.assertRaisesRegex(FileExistsError, "overwrite"):
                copy_runtime_sqlite(source, destination_link)

    def test_rejects_missing_empty_or_oversized_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / "copy.sqlite3"
            missing = root / "missing.sqlite3"
            with self.assertRaisesRegex(FileNotFoundError, "does not exist"):
                copy_runtime_sqlite(missing, destination)

            empty = root / "empty.sqlite3"
            empty.touch()
            with self.assertRaisesRegex(ValueError, "size"):
                copy_runtime_sqlite(empty, destination)

            oversized = root / "oversized.sqlite3"
            with oversized.open("wb") as file_obj:
                file_obj.truncate(MAX_SOURCE_BYTES + 1)
            with self.assertRaisesRegex(ValueError, "size"):
                copy_runtime_sqlite(oversized, destination)

    def test_timeout_is_bounded_and_leaves_no_partial_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)

            with patch(
                "scripts.copy_runtime_sqlite.time.monotonic",
                side_effect=[0.0, BACKUP_TIMEOUT_SECONDS + 1.0],
            ):
                with self.assertRaisesRegex(TimeoutError, "deadline"):
                    copy_runtime_sqlite(source, destination)

            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob(".copy.sqlite3.*.tmp")), [])

    def test_rejects_invalid_timeout_without_creating_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)

            for timeout in (0.0, -1.0, BACKUP_TIMEOUT_SECONDS + 0.1):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    copy_runtime_sqlite(
                        source,
                        destination,
                        timeout_seconds=timeout,
                    )
            self.assertFalse(destination.exists())

    def test_corrupt_source_fails_closed_without_partial_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            source.write_bytes(os.urandom(4096))

            with self.assertRaisesRegex(RuntimeError, "consistent"):
                copy_runtime_sqlite(source, destination)

            self.assertFalse(destination.exists())
            self.assertEqual(list(root.glob(".copy.sqlite3.*.tmp")), [])

    def test_cli_creates_copy_without_emitting_database_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)

            result = main(
                [
                    "--source",
                    str(source),
                    "--destination",
                    str(destination),
                ]
            )

            self.assertEqual(result, 0)
            with sqlite3.connect(destination) as copied:
                self.assertEqual(
                    copied.execute("SELECT value FROM values_for_test").fetchall(),
                    [("preserved",)],
                )

    def test_profile_copy_is_root_bounded_and_source_nonmutating(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            source = profile / "collection.anki2"
            destination_root = root / "snapshot"
            destination_root.mkdir()
            destination = destination_root / "collection.anki2"
            _database(source)
            source.chmod(0o444)
            before_bytes = source.read_bytes()
            before_mtime = source.stat().st_mtime_ns
            before_source_names = tuple(sorted(path.name for path in profile.iterdir()))

            profile.chmod(0o555)
            source_root.chmod(0o555)
            try:
                copy_anki_profile_collection(
                    source_root,
                    "Owned Profile",
                    destination,
                )
            finally:
                source_root.chmod(0o755)
                profile.chmod(0o755)

            self.assertEqual(source.read_bytes(), before_bytes)
            self.assertEqual(source.stat().st_mtime_ns, before_mtime)
            self.assertEqual(
                tuple(sorted(path.name for path in profile.iterdir())),
                before_source_names,
            )
            self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
            with sqlite3.connect(destination) as copied:
                self.assertEqual(
                    copied.execute("SELECT value FROM values_for_test").fetchall(),
                    [("preserved",)],
                )

    def test_profile_copy_can_make_only_the_destination_group_readable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            source = profile / "collection.anki2"
            destination_root = root / "snapshot"
            destination_root.mkdir()
            destination = destination_root / "collection.anki2"
            _database(source)
            source.chmod(0o600)
            source_mode = source.stat().st_mode & 0o777

            copy_anki_profile_collection(
                source_root,
                "Owned Profile",
                destination,
                group_readable_destination=True,
            )

            self.assertEqual(source.stat().st_mode & 0o777, source_mode)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o640)

    def test_direct_copy_rejects_group_readable_cli_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "profiles.sqlite3"
            destination = root / "copy.sqlite3"
            _database(source)

            with self.assertRaisesRegex(SystemExit, "only valid with --source-root"):
                main(
                    [
                        "--source",
                        str(source),
                        "--destination",
                        str(destination),
                        "--group-readable-destination",
                    ]
                )

            self.assertFalse(destination.exists())

    def test_offline_profile_copy_reads_wal_header_without_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            source = profile / "collection.anki2"
            destination_root = root / "snapshot"
            destination_root.mkdir()
            destination = destination_root / "collection.anki2"
            with sqlite3.connect(source) as connection:
                self.assertEqual(
                    connection.execute("PRAGMA journal_mode=WAL").fetchone()[0],
                    "wal",
                )
                connection.execute(
                    "CREATE TABLE values_for_test (value TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO values_for_test (value) VALUES ('offline-wal')"
                )
                connection.commit()
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            sidecars = tuple(
                Path(f"{source}{suffix}")
                for suffix in ("-wal", "-shm", "-journal")
            )
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)
            profile.chmod(0o555)
            source_root.chmod(0o555)
            try:
                copy_anki_profile_collection(
                    source_root,
                    "Owned Profile",
                    destination,
                    immutable_source=True,
                )
            finally:
                source_root.chmod(0o755)
                profile.chmod(0o755)

            self.assertFalse(any(sidecar.exists() for sidecar in sidecars))
            with sqlite3.connect(destination) as copied:
                self.assertEqual(
                    copied.execute("SELECT value FROM values_for_test").fetchall(),
                    [("offline-wal",)],
                )

    def test_offline_profile_copy_rejects_any_sqlite_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            source = profile / "collection.anki2"
            _database(source)
            Path(f"{source}-wal").write_bytes(b"not safe to ignore")

            with self.assertRaisesRegex(ValueError, "sidecar"):
                copy_anki_profile_collection(
                    source_root,
                    "Owned Profile",
                    root / "copy.anki2",
                    immutable_source=True,
                )

    def test_profile_copy_uses_anki_scoped_integrity_for_unicase(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            source = profile / "collection.anki2"
            destination = root / "copy.anki2"
            with sqlite3.connect(source) as connection:
                connection.create_collation(
                    "unicase",
                    lambda left, right: (left > right) - (left < right),
                )
                connection.execute("CREATE TABLE col (id INTEGER PRIMARY KEY)")
                connection.execute(
                    "CREATE TABLE notes (id INTEGER PRIMARY KEY, flds TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE INDEX ix_notes_flds ON notes (flds)"
                )
                connection.execute(
                    "CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE tags ("
                    "tag TEXT PRIMARY KEY COLLATE unicase"
                    ") WITHOUT ROWID"
                )
                connection.execute("INSERT INTO col VALUES (1)")
                connection.execute("INSERT INTO notes VALUES (2, 'field')")
                connection.execute("INSERT INTO cards VALUES (3, 2)")
                connection.execute("INSERT INTO tags VALUES ('Tag')")

            with sqlite3.connect(source) as connection:
                with self.assertRaisesRegex(sqlite3.OperationalError, "unicase"):
                    connection.execute("PRAGMA quick_check").fetchall()

            copy_anki_profile_collection(
                source_root,
                "Owned Profile",
                destination,
            )

            with sqlite3.connect(destination) as copied:
                self.assertEqual(
                    copied.execute("SELECT id, flds FROM notes").fetchall(),
                    [(2, "field")],
                )

    def test_profile_copy_rejects_traversal_and_symlinked_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            real_profile = root / "real-profile"
            source_root.mkdir()
            real_profile.mkdir()
            _database(real_profile / "collection.anki2")
            (source_root / "Linked Profile").symlink_to(
                real_profile,
                target_is_directory=True,
            )
            destination = root / "collection.anki2"

            for profile_name in (
                "../real-profile",
                "..",
                " Owned Profile",
                "a/b",
                "a" * 256,
            ):
                with (
                    self.subTest(profile_name=profile_name),
                    self.assertRaisesRegex(
                        ValueError,
                        "unsafe",
                    ),
                ):
                    copy_anki_profile_collection(
                        source_root,
                        profile_name,
                        destination,
                    )
            with self.assertRaisesRegex(ValueError, "non-symlink"):
                copy_anki_profile_collection(
                    source_root,
                    "Linked Profile",
                    destination,
                )

    def test_profile_cli_resolves_only_expected_collection_below_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_root = root / "source-anki-data"
            profile = source_root / "Owned Profile"
            profile.mkdir(parents=True)
            _database(profile / "collection.anki2")
            destination = root / "collection.anki2"

            result = main(
                [
                    "--source-root",
                    str(source_root),
                    "--expected-profile-name",
                    "Owned Profile",
                    "--destination",
                    str(destination),
                ]
            )

            self.assertEqual(result, 0)
            with sqlite3.connect(destination) as copied:
                self.assertEqual(
                    copied.execute("SELECT value FROM values_for_test").fetchall(),
                    [("preserved",)],
                )


def _database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE values_for_test (value TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO values_for_test (value) VALUES (?)",
            ("preserved",),
        )


if __name__ == "__main__":
    unittest.main()
