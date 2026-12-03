"""Tests for safe short-CJK corpus index backfills."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    ShortCjkTermIndexProgress,
    short_cjk_terms_storage_is_compact,
)
from scripts.safe_backfill_short_cjk_terms import (
    BackfillProgressReporter,
    DEFAULT_CHECK_TERM,
    SafeBackfillConfig,
    compact_database,
    install_staged_index,
    run,
)


def _search_settings() -> CorpusSearchSettings:
    return CorpusSearchSettings(
        candidate_limit=100_000,
        query_timeout_seconds=0.0,
        parallelism=1,
        debug=False,
    )


class SafeBackfillShortCjkTermsTests(unittest.TestCase):
    def test_run_builds_valid_staging_copy_without_mutating_target(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "zhwiki_index.sqlite3"
            _write_schema1_index(target, DEFAULT_CHECK_TERM)

            result = run(
                SafeBackfillConfig(
                    target=target,
                    source=target,
                    source_immutable=False,
                    staging_dir=root,
                    backup_dir=root,
                    install=False,
                    force=False,
                    keep_backup=True,
                    batch_size=1,
                    backup_pages=1,
                    check_terms=(DEFAULT_CHECK_TERM,),
                    progress_seconds=0.0,
                    install_retries=1,
                    install_retry_seconds=0.1,
                    search_settings=_search_settings(),
                )
            )

            target_metadata = _metadata(target)
            staging_metadata = _metadata(result.staging_path)
            staging_compact = _short_cjk_storage_is_compact(result.staging_path)
            staging_legacy_index = _legacy_short_cjk_index(result.staging_path)
            staging_searcher = ChineseOnlyIndexedCorpusSearcher(
                result.staging_path,
                _search_settings(),
            )
            results = staging_searcher.search(DEFAULT_CHECK_TERM, limit=5)

        self.assertEqual(target_metadata["schema_version"], "1")
        self.assertNotIn("short_cjk_terms", target_metadata)
        self.assertEqual(staging_metadata["schema_version"], "2")
        self.assertEqual(staging_metadata["short_cjk_terms"], "1")
        self.assertTrue(staging_compact)
        self.assertFalse(staging_legacy_index)
        self.assertEqual(len(results), 1)
        self.assertGreater(result.term_rows_inserted, 0)
        self.assertIsNone(result.installed_path)

    def test_run_forces_staging_out_of_wal_mode(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "general_index.sqlite3"
            _write_schema1_index(target, DEFAULT_CHECK_TERM)
            _set_journal_mode(target, "WAL")

            result = run(
                SafeBackfillConfig(
                    target=target,
                    source=target,
                    source_immutable=False,
                    staging_dir=root,
                    backup_dir=root,
                    install=False,
                    force=False,
                    keep_backup=True,
                    batch_size=1,
                    backup_pages=1,
                    check_terms=(DEFAULT_CHECK_TERM,),
                    progress_seconds=0.0,
                    install_retries=1,
                    install_retry_seconds=0.1,
                    search_settings=_search_settings(),
                )
            )

            staging_journal = _journal_mode(result.staging_path)

        self.assertEqual(staging_journal, "delete")
        self.assertFalse(Path(f"{result.staging_path}-wal").exists())

    def test_run_installs_validated_staging_copy_and_retains_previous_target(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "clean_backup.sqlite3"
            target = root / "zhwiki_index.sqlite3"
            _write_schema1_index(source, DEFAULT_CHECK_TERM)
            _write_schema1_index(target, "\u8ffd\u5287")

            result = run(
                SafeBackfillConfig(
                    target=target,
                    source=source,
                    source_immutable=False,
                    staging_dir=root,
                    backup_dir=root,
                    install=True,
                    force=False,
                    keep_backup=True,
                    batch_size=1,
                    backup_pages=1,
                    check_terms=(DEFAULT_CHECK_TERM,),
                    progress_seconds=0.0,
                    install_retries=1,
                    install_retry_seconds=0.1,
                    search_settings=_search_settings(),
                )
            )

            target_metadata = _metadata(target)
            backup_metadata = _metadata(result.backup_path)
            target_compact = _short_cjk_storage_is_compact(target)
            target_legacy_index = _legacy_short_cjk_index(target)
            searcher = ChineseOnlyIndexedCorpusSearcher(target, _search_settings())
            results = searcher.search(DEFAULT_CHECK_TERM, limit=5)
            backup_exists = result.backup_path.exists()

        self.assertEqual(result.installed_path, target)
        self.assertIsNotNone(result.backup_path)
        self.assertTrue(backup_exists)
        self.assertEqual(target_metadata["schema_version"], "2")
        self.assertEqual(target_metadata["short_cjk_terms"], "1")
        self.assertTrue(target_compact)
        self.assertFalse(target_legacy_index)
        self.assertEqual(backup_metadata["schema_version"], "1")
        self.assertEqual(len(results), 1)

    def test_install_refuses_target_with_sidecars_without_force(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "zhwiki_index.sqlite3"
            staging = root / ".zhwiki_index.sqlite3.staging"
            _write_schema1_index(target, DEFAULT_CHECK_TERM)
            _write_schema1_index(staging, DEFAULT_CHECK_TERM)
            Path(f"{target}-wal").touch()

            with self.assertRaises(RuntimeError):
                install_staged_index(
                    staging,
                    target,
                    backup_dir=root,
                    keep_backup=True,
                    force=False,
                    retries=1,
                    retry_seconds=0.1,
                )

            self.assertTrue(target.exists())
            self.assertTrue(staging.exists())

    def test_compact_database_reclaims_free_pages(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "index.sqlite3"
            connection = sqlite3.connect(path)
            try:
                connection.execute("CREATE TABLE retained (value TEXT NOT NULL)")
                connection.execute("CREATE TABLE discarded (value TEXT NOT NULL)")
                connection.executemany(
                    "INSERT INTO discarded(value) VALUES (?)",
                    [(str(index) * 200,) for index in range(500)],
                )
                connection.execute("DROP TABLE discarded")
                connection.commit()
                free_before = connection.execute("PRAGMA freelist_count").fetchone()[0]
            finally:
                connection.close()

            compact_database(path)

            connection = sqlite3.connect(path)
            try:
                free_after = connection.execute("PRAGMA freelist_count").fetchone()[0]
            finally:
                connection.close()

        self.assertGreater(free_before, 0)
        self.assertEqual(free_after, 0)

    def test_progress_reporter_prints_periodic_progress_and_rolling_eta(self) -> None:
        reporter = BackfillProgressReporter(interval_seconds=30.0)

        with patch("builtins.print") as mocked_print:
            reporter(ShortCjkTermIndexProgress(0, 100, 0, 0.0))
            reporter(ShortCjkTermIndexProgress(10, 100, 100, 10.0))
            reporter(ShortCjkTermIndexProgress(30, 100, 300, 30.0))
            reporter(ShortCjkTermIndexProgress(100, 100, 1_000, 60.0))

        messages = [call.args[0] for call in mocked_print.call_args_list]
        self.assertEqual(len(messages), 3)
        self.assertIn("examples=0/100", messages[0])
        self.assertIn("eta=calculating", messages[0])
        self.assertIn("examples=30/100", messages[1])
        self.assertIn("percent=30.00", messages[1])
        self.assertIn("eta=00:01:10", messages[1])
        self.assertIn("examples=100/100", messages[2])
        self.assertIn("eta=00:00:00", messages[2])

    def test_progress_reporter_marks_empty_backfill_complete(self) -> None:
        reporter = BackfillProgressReporter(interval_seconds=30.0)

        with patch("builtins.print") as mocked_print:
            reporter(ShortCjkTermIndexProgress(0, 0, 0, 0.0))

        message = mocked_print.call_args.args[0]
        self.assertIn("percent=100.00", message)
        self.assertIn("eta=00:00:00", message)


def _write_schema1_index(path: Path, term: str) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute(
            """
            CREATE TABLE examples (
                id INTEGER PRIMARY KEY,
                corpus_key TEXT NOT NULL,
                corpus_name TEXT NOT NULL,
                line_no INTEGER NOT NULL,
                zh TEXT NOT NULL,
                en TEXT NOT NULL
            )
            """
        )
        connection.execute("INSERT INTO metadata(key, value) VALUES ('schema_version', '1')")
        connection.execute("INSERT INTO metadata(key, value) VALUES ('fts_trigram', '0')")
        connection.execute(
            """
            INSERT INTO examples(corpus_key, corpus_name, line_no, zh, en)
            VALUES ('zhwiki', 'zhwiki', 1, ?, '')
            """,
            (f"\u4e0d\u5e38\u559d\u8336\u7684\u4eba\u6e05\u6668{term}\u559d\u8336\u66f4\u5bb9\u6613\u4e0d\u9069\u3002",),
        )
        connection.commit()
    finally:
        connection.close()


def _set_journal_mode(path: Path, mode: str) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute(f"PRAGMA journal_mode = {mode}").fetchone()[0])
    finally:
        connection.close()


def _journal_mode(path: Path | None) -> str:
    if path is None:
        raise AssertionError("expected a path")
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        connection.close()


def _metadata(path: Path | None) -> dict[str, str]:
    if path is None:
        raise AssertionError("expected a path")
    connection = sqlite3.connect(path)
    try:
        return dict(connection.execute("SELECT key, value FROM metadata").fetchall())
    finally:
        connection.close()


def _short_cjk_storage_is_compact(path: Path | None) -> bool:
    if path is None:
        raise AssertionError("expected a path")
    connection = sqlite3.connect(path)
    try:
        return short_cjk_terms_storage_is_compact(connection)
    finally:
        connection.close()


def _legacy_short_cjk_index(path: Path | None) -> bool:
    if path is None:
        raise AssertionError("expected a path")
    connection = sqlite3.connect(path)
    try:
        return (
            connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'index' AND name = 'idx_short_cjk_terms_term'
                """
            ).fetchone()
            is not None
        )
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
