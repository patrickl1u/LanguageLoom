"""Tests for fast immutable corpus release activation."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from anki_builder_app.content.corpora.release_contract import ACTIVE_CORPUS_FILES
from anki_builder_app.corpus_runtime.release import (
    CorpusReleaseCatalog,
    CorpusReleaseUnavailableError,
    _load_snapshot,
    _verify_schema,
)
from scripts.corpus_release import MANIFEST_FILENAME, create_manifest


class CorpusReleaseCatalogTests(unittest.TestCase):
    def test_catalog_activates_exact_manifest_without_rehashing_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release = Path(temp_dir) / "current"
            release.mkdir()
            _create_release(release)
            document = create_manifest(release, release / MANIFEST_FILENAME)
            catalog = CorpusReleaseCatalog(release)

            snapshot = catalog.snapshot()
            activation = catalog.activate()

            self.assertTrue(snapshot.available)
            self.assertEqual(snapshot.total_bytes, document["total_bytes"])
            self.assertEqual(snapshot.files, tuple(sorted(ACTIVE_CORPUS_FILES)))
            self.assertEqual(len(snapshot.release_id), 64)
            self.assertIs(activation.snapshot, snapshot)
            self.assertEqual(set(activation.paths), set(ACTIVE_CORPUS_FILES))
            self.assertEqual(set(catalog.paths()), set(ACTIVE_CORPUS_FILES))
            with self.assertRaises(TypeError):
                activation.paths["new.sqlite3"] = release / "new.sqlite3"  # type: ignore[index]

    def test_catalog_reports_missing_or_invalid_release_without_crashing_health(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release = Path(temp_dir) / "current"
            catalog = CorpusReleaseCatalog(release)
            self.assertFalse(catalog.snapshot().available)
            with self.assertRaises(CorpusReleaseUnavailableError):
                catalog.paths()

            release.mkdir()
            (release / MANIFEST_FILENAME).write_text(
                json.dumps({"format_version": 1, "files": []}),
                encoding="utf-8",
            )
            snapshot = catalog.snapshot()
            self.assertFalse(snapshot.available)
            self.assertIn("exact active file set", snapshot.error)

    def test_manifest_header_contract_rejects_malformed_documents(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release = Path(temp_dir)
            manifest = release / MANIFEST_FILENAME
            invalid_documents = (
                [],
                {"format_version": 999, "files": []},
                {"format_version": 1, "files": "invalid"},
            )
            for document in invalid_documents:
                with self.subTest(document=document):
                    manifest.write_text(json.dumps(document), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        _load_snapshot(release, manifest)

    def test_manifest_rejects_invalid_entry_size_total_and_live_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            release = Path(temp_dir)
            _create_release(release)
            manifest = release / MANIFEST_FILENAME
            original = create_manifest(release, manifest)

            invalid_entry = json.loads(json.dumps(original))
            invalid_entry["files"].append(None)
            manifest.write_text(json.dumps(invalid_entry), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "file entry"):
                _load_snapshot(release, manifest)

            invalid_size = json.loads(json.dumps(original))
            invalid_size["files"][0]["bytes"] += 1
            manifest.write_text(json.dumps(invalid_size), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "size does not match"):
                _load_snapshot(release, manifest)

            invalid_total = json.loads(json.dumps(original))
            invalid_total["total_bytes"] += 1
            manifest.write_text(json.dumps(invalid_total), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "total size"):
                _load_snapshot(release, manifest)

            manifest.write_text(json.dumps(original), encoding="utf-8")

            def mutate(path, _name, _schema):
                path.write_bytes(path.read_bytes() + b"changed")

            with (
                patch(
                    "anki_builder_app.corpus_runtime.release._verify_schema",
                    side_effect=mutate,
                ),
                self.assertRaisesRegex(RuntimeError, "changed during activation"),
            ):
                _load_snapshot(release, manifest)

    def test_schema_validation_rejects_manifest_and_database_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Path(temp_dir) / "word_frequency.sqlite3"
            with sqlite3.connect(database) as connection:
                connection.execute(
                    "CREATE TABLE word_frequency (term TEXT PRIMARY KEY)"
                )

            with self.assertRaisesRegex(ValueError, "manifest schema is invalid"):
                _verify_schema(database, database.name, None)
            with self.assertRaisesRegex(ValueError, "schema does not satisfy"):
                _verify_schema(database, database.name, {"word_frequency": ["term"]})
            with self.assertRaisesRegex(ValueError, "missing required columns"):
                _verify_schema(
                    database,
                    database.name,
                    {"word_frequency": ["term", "count"]},
                )


def _create_release(root: Path) -> None:
    for name in ACTIVE_CORPUS_FILES:
        with sqlite3.connect(root / name) as connection:
            if name == "word_frequency.sqlite3":
                connection.executescript(
                    """
                    CREATE TABLE word_frequency (term TEXT PRIMARY KEY, count INTEGER NOT NULL);
                    INSERT INTO word_frequency VALUES ('term', 12);
                    """
                )
            else:
                connection.executescript(
                    """
                    CREATE TABLE examples (
                        id INTEGER PRIMARY KEY,
                        corpus_key TEXT NOT NULL,
                        corpus_name TEXT NOT NULL,
                        line_no INTEGER NOT NULL,
                        zh TEXT NOT NULL,
                        en TEXT NOT NULL
                    );
                    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO examples VALUES (1, 'test', 'Test', 1, 'term sentence', 'translation');
                    INSERT INTO metadata VALUES ('format', 'test');
                    """
                )


if __name__ == "__main__":
    unittest.main()
