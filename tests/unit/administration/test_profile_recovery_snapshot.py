"""Tests for read-only recovery discovery from copied Anki SQLite data."""

from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from anki_builder_app.administration.profile_recovery_snapshot import (
    SqliteProfileRecoverySnapshotReader,
)

from tests.helpers.profile_recovery_snapshot import (
    _base_schema,
    _inventory_rows,
    _normalized_collection,
)


class ProfileRecoverySnapshotReaderTests(unittest.TestCase):
    def test_reads_normalized_inventory_with_children_and_filtered_cards(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot)

            inventory = SqliteProfileRecoverySnapshotReader().read(
                snapshot,
                target_deck_name="Chinese",
                target_model_name="Owned Model",
            )

        self.assertEqual(inventory.note_count, 3)
        self.assertEqual(inventory.note_ids_sha256, _ids_sha256((1, 2, 3)))
        self.assertEqual(inventory.card_count, 6)
        self.assertEqual(
            inventory.card_ids_sha256,
            _ids_sha256((101, 102, 103, 104, 105, 106)),
        )
        self.assertEqual(inventory.target_card_count, 4)
        self.assertEqual(
            inventory.target_card_ids_sha256,
            _ids_sha256((101, 102, 105, 106)),
        )
        self.assertTrue(inventory.target_deck_present)
        self.assertTrue(inventory.target_model_present)
        for digest in (
            inventory.note_content_sha256,
            inventory.card_state_sha256,
            inventory.model_definitions_sha256,
            inventory.deck_definitions_sha256,
        ):
            self.assertEqual(len(digest), 64)

    def test_legacy_json_inventory_is_supported_without_mutating_snapshot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "collection.anki2"
            _legacy_collection(snapshot)
            snapshot.chmod(0o444)
            before_bytes = snapshot.read_bytes()
            before_mtime = snapshot.stat().st_mtime_ns
            before_names = sorted(path.name for path in root.iterdir())

            inventory = SqliteProfileRecoverySnapshotReader().read(
                snapshot,
                target_deck_name="Chinese",
                target_model_name="Owned Model",
            )

            after_bytes = snapshot.read_bytes()
            after_mtime = snapshot.stat().st_mtime_ns
            after_names = sorted(path.name for path in root.iterdir())

        self.assertEqual(inventory.target_card_count, 3)
        self.assertEqual(
            inventory.target_card_ids_sha256,
            _ids_sha256((101, 102, 105)),
        )
        self.assertEqual(after_bytes, before_bytes)
        self.assertEqual(after_mtime, before_mtime)
        self.assertEqual(after_names, before_names)

    def test_semantic_digests_bind_native_content_state_and_definitions(
        self,
    ) -> None:
        cases = (
            (
                "note fields",
                "UPDATE notes SET flds = 'changed\x1f[sound:one.mp3]' WHERE id = 1",
                "note_content_sha256",
            ),
            (
                "note tags",
                "UPDATE notes SET tags = ' changed ' WHERE id = 1",
                "note_content_sha256",
            ),
            (
                "card schedule",
                "UPDATE cards SET due = 999 WHERE id = 101",
                "card_state_sha256",
            ),
            (
                "model template",
                "UPDATE templates SET config = X'6368616E676564' "
                "WHERE ntid = 30 AND ord = 0",
                "model_definitions_sha256",
            ),
            (
                "model styling",
                "UPDATE notetypes SET config = X'6368616E676564' WHERE id = 30",
                "model_definitions_sha256",
            ),
            (
                "deck config",
                "UPDATE deck_config SET config = X'6368616E676564' WHERE id = 1",
                "deck_definitions_sha256",
            ),
        )
        reader = SqliteProfileRecoverySnapshotReader()
        for label, statement, digest_field in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                snapshot = Path(directory) / "collection.anki2"
                _normalized_collection(snapshot)
                before = reader.read(
                    snapshot,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )
                with sqlite3.connect(snapshot) as connection:
                    connection.create_collation(
                        "unicase",
                        lambda left, right: (left > right) - (left < right),
                    )
                    connection.execute(statement)
                after = reader.read(
                    snapshot,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )

                self.assertNotEqual(
                    getattr(before, digest_field),
                    getattr(after, digest_field),
                )

    def test_rejects_note_fields_that_do_not_match_the_model_definition(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot)
            with sqlite3.connect(snapshot) as connection:
                connection.execute("UPDATE notes SET flds = 'one' WHERE id = 1")

            with self.assertRaisesRegex(RuntimeError, "field count"):
                SqliteProfileRecoverySnapshotReader().read(
                    snapshot,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )

    def test_large_inventory_returns_only_counts_and_streamed_digests(self) -> None:
        added = 5_000
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot)
            with sqlite3.connect(snapshot) as connection:
                connection.executemany(
                    "INSERT INTO notes (id, mid, tags, flds) VALUES (?, 30, '', ?)",
                    (
                        (note_id, f"word-{note_id}\x1f")
                        for note_id in range(4, added + 4)
                    ),
                )
                connection.executemany(
                    "INSERT INTO cards ("
                    "id, nid, did, ord, type, queue, due, ivl, factor, reps, "
                    "lapses, left, odue, odid, flags, data) "
                    "VALUES (?, ?, 10, 0, 0, 0, ?, 0, 0, 0, 0, 0, 0, 0, 0, '')",
                    (
                        (card_id, note_id, card_id)
                        for card_id, note_id in zip(
                            range(107, added + 107),
                            range(4, added + 4),
                            strict=True,
                        )
                    ),
                )

            inventory = SqliteProfileRecoverySnapshotReader().read(
                snapshot,
                target_deck_name="Chinese",
                target_model_name="Owned Model",
            )

        self.assertEqual(inventory.note_count, added + 3)
        self.assertEqual(
            inventory.note_ids_sha256,
            _ids_sha256(tuple(range(1, added + 4))),
        )
        self.assertEqual(inventory.card_count, added + 6)
        self.assertEqual(
            inventory.card_ids_sha256,
            _ids_sha256(tuple(range(101, added + 107))),
        )
        self.assertEqual(inventory.target_card_count, added + 4)
        self.assertFalse(hasattr(inventory, "note_ids"))
        self.assertFalse(hasattr(inventory, "card_ids"))

    def test_normalized_inventory_ignores_unavailable_anki_unicase_table(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot)
            with sqlite3.connect(snapshot) as connection:
                connection.create_collation(
                    "unicase",
                    lambda left, right: (left > right) - (left < right),
                )
                connection.execute(
                    "CREATE TABLE tags ("
                    "tag TEXT PRIMARY KEY COLLATE unicase, "
                    "usn INTEGER NOT NULL) WITHOUT ROWID"
                )
                connection.execute("INSERT INTO tags VALUES ('tag', 0)")
            with sqlite3.connect(snapshot) as connection:
                with self.assertRaisesRegex(sqlite3.OperationalError, "unicase"):
                    connection.execute("PRAGMA quick_check").fetchall()

            inventory = SqliteProfileRecoverySnapshotReader().read(
                snapshot,
                target_deck_name="Chinese",
                target_model_name="Owned Model",
            )

        self.assertEqual(inventory.note_count, 3)
        self.assertEqual(inventory.card_count, 6)
        self.assertEqual(inventory.target_card_count, 4)

    def test_scoped_integrity_check_rejects_corrupt_consumed_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot)
            with sqlite3.connect(snapshot) as connection:
                connection.execute("CREATE INDEX ix_notes_flds ON notes(flds)")
                notes_root = connection.execute(
                    "SELECT rootpage FROM sqlite_schema WHERE name = 'notes'"
                ).fetchone()[0]
                connection.execute("PRAGMA writable_schema = ON")
                connection.execute(
                    "UPDATE sqlite_schema SET rootpage = ? "
                    "WHERE name = 'ix_notes_flds'",
                    (notes_root,),
                )

            with self.assertRaisesRegex(RuntimeError, "notes table failed"):
                SqliteProfileRecoverySnapshotReader().read(
                    snapshot,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )

    def test_deck_presence_is_exact_while_child_search_is_case_insensitive(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "collection.anki2"
            _normalized_collection(snapshot, exact_parent=False)

            inventory = SqliteProfileRecoverySnapshotReader().read(
                snapshot,
                target_deck_name="Chinese",
                target_model_name="Missing Model",
            )

        self.assertFalse(inventory.target_deck_present)
        self.assertFalse(inventory.target_model_present)
        self.assertEqual(inventory.target_card_count, 4)
        self.assertEqual(
            inventory.target_card_ids_sha256,
            _ids_sha256((101, 102, 105, 106)),
        )

    def test_rejects_incomplete_schema_and_malformed_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing_column = root / "collection.anki2"
            with sqlite3.connect(missing_column) as connection:
                connection.execute(
                    "CREATE TABLE col ("
                    "id INTEGER PRIMARY KEY, ver INTEGER NOT NULL, "
                    "models TEXT NOT NULL, decks TEXT NOT NULL, "
                    "dconf TEXT NOT NULL)"
                )
                connection.execute("INSERT INTO col VALUES (1, 11, '{}', '{}', '{}')")
                connection.execute(
                    "CREATE TABLE notes ("
                    "id INTEGER PRIMARY KEY, mid INTEGER NOT NULL, "
                    "tags TEXT NOT NULL, flds TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE cards ("
                    "id INTEGER PRIMARY KEY, nid INTEGER NOT NULL, "
                    "did INTEGER NOT NULL, ord INTEGER NOT NULL, "
                    "type INTEGER NOT NULL, queue INTEGER NOT NULL, "
                    "due INTEGER NOT NULL, ivl INTEGER NOT NULL, "
                    "factor INTEGER NOT NULL, reps INTEGER NOT NULL, "
                    "lapses INTEGER NOT NULL, left INTEGER NOT NULL, "
                    "odue INTEGER NOT NULL, flags INTEGER NOT NULL, "
                    "data TEXT NOT NULL)"
                )

            with self.assertRaisesRegex(RuntimeError, "cards.odid schema"):
                SqliteProfileRecoverySnapshotReader().read(
                    missing_column,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )

        with tempfile.TemporaryDirectory() as directory:
            malformed = Path(directory) / "collection.anki2"
            malformed.write_bytes(os.urandom(4_096))
            with self.assertRaisesRegex(RuntimeError, "invalid or unreadable"):
                SqliteProfileRecoverySnapshotReader().read(
                    malformed,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )

    def test_rejects_malformed_or_ambiguous_legacy_json(self) -> None:
        for metadata in (
            "{not-json",
            '{"10":{"id":10,"name":"Chinese"},"10":{"id":10,"name":"Other"}}',
            '{"10":{"id":11,"name":"Chinese"}}',
            '{"010":{"id":10,"name":"Chinese"}}',
            '{"10":{"id":10,"name":"Chinese","invalid":NaN}}',
            '{"999999999999999999999999":{"id":10,"name":"Chinese"}}',
            '{"9223372036854775808":{"id":9223372036854775808,"name":"Chinese"}}',
        ):
            with (
                self.subTest(metadata=metadata),
                tempfile.TemporaryDirectory() as directory,
            ):
                snapshot = Path(directory) / "collection.anki2"
                _legacy_collection(snapshot, decks_json=metadata)

                with self.assertRaisesRegex(RuntimeError, "deck metadata"):
                    SqliteProfileRecoverySnapshotReader().read(
                        snapshot,
                        target_deck_name="Chinese",
                        target_model_name="Owned Model",
                    )

    def test_rejects_unknown_or_mismatched_schema_versions(self) -> None:
        cases = (
            ("legacy-unsupported", _legacy_collection, 13, "schema version"),
            ("legacy-normalized-version", _legacy_collection, 18, "incomplete"),
            ("normalized-legacy-version", _normalized_collection, 14, "incomplete"),
            ("normalized-future-version", _normalized_collection, 19, "schema version"),
        )
        for name, create, version, message in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                snapshot = Path(directory) / "collection.anki2"
                create(snapshot, version=version)

                with self.assertRaisesRegex(RuntimeError, message):
                    SqliteProfileRecoverySnapshotReader().read(
                        snapshot,
                        target_deck_name="Chinese",
                        target_model_name="Owned Model",
                    )

    def test_rejects_symlink_and_noncanonical_snapshot_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.anki2"
            _legacy_collection(source)
            linked = root / "collection.anki2"
            linked.symlink_to(source)

            with self.assertRaisesRegex(ValueError, "non-symlink"):
                SqliteProfileRecoverySnapshotReader().read(
                    linked,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )
            with self.assertRaisesRegex(ValueError, "collection.anki2"):
                SqliteProfileRecoverySnapshotReader().read(
                    source,
                    target_deck_name="Chinese",
                    target_model_name="Owned Model",
                )


def _legacy_collection(
    path: Path,
    *,
    decks_json: str | None = None,
    version: int = 11,
) -> None:
    decks = decks_json or json.dumps(
        {
            "10": {"id": 10, "name": "Chinese", "conf": 1},
            "11": {"id": 11, "name": "Chinese::Child", "conf": 1},
            "12": {"id": 12, "name": "Chinese Extended", "conf": 1},
            "13": {"id": 13, "name": "Other Child", "conf": 1},
            "20": {"id": 20, "name": "Filtered", "dyn": 1},
        },
        separators=(",", ":"),
    )
    models = json.dumps(
        {
            "30": {
                "id": 30,
                "name": "Owned Model",
                "css": ".card{}",
                "flds": [
                    {"name": "Expression", "ord": 0},
                    {"name": "Audio", "ord": 1},
                ],
                "tmpls": [
                    {
                        "name": "Recognition",
                        "ord": 0,
                        "qfmt": "{{Expression}}",
                        "afmt": "{{Audio}}",
                    }
                ],
            }
        },
        separators=(",", ":"),
    )
    dconf = json.dumps(
        {"1": {"id": 1, "name": "Default", "new": {"perDay": 20}}},
        separators=(",", ":"),
    )
    with sqlite3.connect(path) as connection:
        _base_schema(
            connection,
            decks=decks,
            models=models,
            dconf=dconf,
            version=version,
        )
        _inventory_rows(connection)


def _ids_sha256(values: tuple[int, ...]) -> str:
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


if __name__ == "__main__":
    unittest.main()
