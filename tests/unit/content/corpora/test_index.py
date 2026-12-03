from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from anki_builder_app.content.corpora import index as corpus_index
from anki_builder_app.content.corpora.models import Example, SearchResult
from anki_builder_app.content.corpora.store import CorpusStore, InstalledCorpus
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
    IndexedCorpusSearchTask,
    build_index,
    default_index_path,
    search_indexed_corpora,
)
from tests.helpers.beginner_corpus import corpus_index as build_fixture_index

TERM_WUSHI = "\u52d9\u5be6"
TERM_ZHUIJU = "\u8ffd\u5287"
TERM_KONGFU = "\u7a7a\u8179"


def _search_settings(
    *,
    candidate_limit: int = 100_000,
    query_timeout_seconds: float = 0.0,
    parallelism: int = 1,
    debug: bool = False,
    deadline_monotonic: float = 0.0,
) -> CorpusSearchSettings:
    return CorpusSearchSettings(
        candidate_limit=candidate_limit,
        query_timeout_seconds=query_timeout_seconds,
        parallelism=parallelism,
        debug=debug,
        deadline_monotonic=deadline_monotonic,
    )


class IndexedCorpusParallelSearchTests(unittest.TestCase):
    def test_beginner_single_character_timeout_leaves_time_for_other_indexes_and_forms(self):
        clock = [0.0]

        class DeadlineAwareSearcher:
            def __init__(self, index_path: str, settings: CorpusSearchSettings) -> None:
                self.index_path = index_path
                self.settings = settings
                self.last_candidate_count = 0
                self.last_search_timed_out = False

            def corpus_keys(self) -> list[str]:
                return ["one"]

            def search(self, term: str, *, limit: int, corpus_keys: list[str], after_id: int) -> list[SearchResult]:
                del limit, corpus_keys, after_id
                if self.index_path.endswith("slow.sqlite3") and term == "开":
                    clock[0] = self.settings.query_deadline_monotonic
                    self.last_search_timed_out = True
                    self.last_candidate_count = 1
                    return [SearchResult(Example("这里开门。", "Open the door.", self.index_path), 1.0, ())]
                self.last_candidate_count = 1
                self.last_search_timed_out = False
                return [SearchResult(Example(f"这里{term}门。", "Open the door.", self.index_path), 1.0, ())]

        tasks = [
            IndexedCorpusSearchTask(Path(f"{name}.sqlite3"), name, ("开", "開"), DeadlineAwareSearcher)  # type: ignore[arg-type]
            for name in ("slow", "later")
        ]
        settings = CorpusSearchSettings(
            candidate_limit=10, query_timeout_seconds=0, parallelism=1,
            debug=False, deadline_monotonic=10.0, selection_policy="chinese_beginner_v1",
        )
        with patch.object(corpus_index.time, "monotonic", side_effect=lambda: clock[0]):
            results = search_indexed_corpora(tasks, limit=10, settings=settings)

        self.assertTrue(any(result.task.label == "slow" and result.timed_out for result in results))
        self.assertEqual(
            {(result.task.label, result.term) for result in results if result.matches},
            {("slow", "开"), ("slow", "開"), ("later", "开"), ("later", "開")},
        )

    def test_beginner_range_seek_matches_filter_even_when_corpora_are_interleaved(self):
        with TemporaryDirectory() as directory:
            path = build_fixture_index(Path(directory), {
                key: [(f"我每天学习第{i}课。", "I study.") for i in range(3)] for key in ("unpc", "bwb")})
            with sqlite3.connect(path) as connection:
                connection.execute("UPDATE examples SET corpus_key = 'bwb' WHERE id = 2")
                connection.row_factory = sqlite3.Row
                standard = corpus_index.query_candidates(connection, "学习", ["bwb"], 100)
                beginner = corpus_index.query_candidates(connection, "学习", ["bwb"], 100, narrow_corpus_range=True)
                self.assertEqual([r["id"] for r in standard], [2, 4, 5, 6])
                self.assertEqual([dict(r) for r in beginner], [dict(r) for r in standard])
            self.assertEqual(IndexedCorpusSearcher(path, _search_settings()).corpus_keys(), ["unpc", "bwb"])

    def test_beginner_shares_scan_budget_across_corpora_and_forms(self):
        with TemporaryDirectory() as directory:
            path = build_fixture_index(Path(directory), {key: [(f"我每天学习第{i}课。", "I study.") for i in range(20)]
                                                  for key in ("unpc", "bwb", "ted2020")})
            settings = CorpusSearchSettings(9, 0, 1, False, selection_policy="chinese_beginner_v1")
            results = search_indexed_corpora([IndexedCorpusSearchTask(path, "general", ("学习", "学"))],
                                           limit=100, settings=settings)
            self.assertLessEqual(sum(len(x.matches) for x in results), 9)
            self.assertEqual({m.example.ref.split(":")[0] for x in results for m in x.matches}, {"unpc", "bwb", "ted2020"})

    def test_searchers_and_batches_require_explicit_settings(self) -> None:
        with self.assertRaises(TypeError):
            IndexedCorpusSearcher(Path("index.sqlite3"))
        with self.assertRaises(TypeError):
            search_indexed_corpora([], limit=5)

    def test_beginner_backfills_empty_later_corpora_without_repeating_or_exceeding_raw_budget(self):
        for term in ("学", "学习", "学习者"):
            with self.subTest(term=term), TemporaryDirectory() as directory:
                path = build_fixture_index(Path(directory), {
                    "bwb": [(f"我是{term}第{i}位。", "An example.") for i in range(20)],
                    "mac": [("天气很好。", "Nice weather.")],
                })
                raw_ids = []
                original_cursor = corpus_index._candidate_cursor

                def recording_cursor(*args, _query=original_cursor, _ids=raw_ids, **kwargs):
                    cursor = _query(*args, **kwargs)
                    if cursor is None:
                        return None

                    def rows():
                        for row in cursor:
                            _ids.append(row["id"])
                            yield row

                    return rows()

                settings = CorpusSearchSettings(12, 0, 1, False, selection_policy="chinese_beginner_v1")
                with patch.object(corpus_index, "_candidate_cursor", side_effect=recording_cursor):
                    result = search_indexed_corpora(
                        [IndexedCorpusSearchTask(path, "literary", (term,))],
                        limit=100, settings=settings,
                    )
                matches = [match.zh for part in result for match in part.matches]
                self.assertEqual(len(matches), 12)
                self.assertEqual(len(set(matches)), 12)
                self.assertEqual(len(raw_ids), 12)
                self.assertEqual(len(set(raw_ids)), 12)

    def test_build_index_indexes_selected_manifest_corpora(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            included_zh = root / "included.zh"
            included_en = root / "included.en"
            skipped_zh = root / "skipped.zh"
            skipped_en = root / "skipped.en"
            included_zh.write_text(
                f"{_sentence_for(TERM_WUSHI)}\n\n{_sentence_for(TERM_ZHUIJU)}\n",
                encoding="utf-8",
            )
            included_en.write_text("A pragmatic example.\n\nA drama example.\n", encoding="utf-8")
            skipped_zh.write_text(f"{_sentence_for(TERM_WUSHI)}\n", encoding="utf-8")
            skipped_en.write_text("Skipped.\n", encoding="utf-8")

            store = CorpusStore(root)
            store.save_manifest(
                {
                    "general": InstalledCorpus(
                        key="general",
                        name="general corpus",
                        zh_path=str(included_zh),
                        en_path=str(included_en),
                        priority=10,
                        url="file://general",
                    ),
                    "skipped": InstalledCorpus(
                        key="skipped",
                        name="skipped corpus",
                        zh_path=str(skipped_zh),
                        en_path=str(skipped_en),
                        priority=1,
                        url="file://skipped",
                    ),
                }
            )

            index_path = build_index(store, corpus_keys=["general"])
            self.assertEqual(index_path, default_index_path(store))
            connection = sqlite3.connect(index_path)
            connection.row_factory = sqlite3.Row
            try:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM examples").fetchone()[0],
                    2,
                )
                self.assertEqual(corpus_index.metadata_value(connection, "schema_version"), "2")
                self.assertIn(corpus_index.metadata_value(connection, "fts_trigram"), {"0", "1"})
                self.assertEqual(corpus_index.metadata_value(connection, "short_cjk_terms"), "1")
                self.assertTrue(corpus_index.short_cjk_terms_storage_is_compact(connection))
                self.assertIsNone(_legacy_short_cjk_index(connection))
                self.assertEqual(
                    connection.execute("SELECT DISTINCT corpus_key FROM examples").fetchall()[0]["corpus_key"],
                    "general",
                )
            finally:
                connection.close()

    def test_create_fts_table_reports_unavailable_when_create_fails(self) -> None:
        connection = Mock()
        connection.execute.side_effect = sqlite3.OperationalError("no such module: fts5")

        self.assertFalse(corpus_index.create_fts_table(connection))

    def test_insert_rows_returns_first_row_id_and_insert_fts_rows(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            connection = sqlite3.connect(index_path)
            try:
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
                fts_available = corpus_index.create_fts_table(connection)
                first_id = corpus_index.insert_rows(
                    connection,
                    [
                        ("general", "general corpus", 1, _sentence_for(TERM_WUSHI), "one"),
                        ("general", "general corpus", 2, _sentence_for(TERM_ZHUIJU), "two"),
                    ],
                )
                self.assertEqual(first_id, 1)
                if fts_available:
                    corpus_index.insert_fts_rows(
                        connection,
                        [(1, _sentence_for(TERM_WUSHI)), (2, _sentence_for(TERM_ZHUIJU))],
                    )
                    self.assertEqual(
                        connection.execute("SELECT COUNT(*) FROM examples_fts").fetchone()[0],
                        2,
                    )
            finally:
                connection.close()

    def test_search_indexed_corpora_preserves_source_and_term_order(self) -> None:
        with TemporaryDirectory() as temp_dir:
            first_index = Path(temp_dir) / "first.sqlite3"
            second_index = Path(temp_dir) / "second.sqlite3"
            _write_test_index(
                first_index,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[
                    (TERM_WUSHI, "A pragmatic example."),
                    (TERM_ZHUIJU, "She catches up on dramas."),
                ],
            )
            _write_test_index(
                second_index,
                corpus_key="literary",
                corpus_name="literary corpus",
                rows=[(TERM_WUSHI, "A literary pragmatic example.")],
            )

            results = search_indexed_corpora(
                [
                    IndexedCorpusSearchTask(
                        index_path=first_index,
                        label="general",
                        terms=(TERM_WUSHI, TERM_ZHUIJU),
                        searcher_cls=IndexedCorpusSearcher,
                    ),
                    IndexedCorpusSearchTask(
                        index_path=second_index,
                        label="literary",
                        terms=(TERM_WUSHI,),
                        searcher_cls=IndexedCorpusSearcher,
                    ),
                ],
                limit=5,
                settings=_search_settings(parallelism=2),
            )

        self.assertEqual(
            [(result.task.label, result.term) for result in results],
            [("general", TERM_WUSHI), ("general", TERM_ZHUIJU), ("literary", TERM_WUSHI)],
        )
        self.assertTrue(all(result.error is None for result in results))
        self.assertEqual([len(result.matches) for result in results], [1, 1, 1])

    def test_search_indexed_corpora_handles_empty_tasks_and_search_errors(self) -> None:
        class BrokenSearcher:
            def __init__(self, index_path: str, settings: CorpusSearchSettings) -> None:
                del settings
                raise RuntimeError(index_path)

        class RaisingSearcher:
            last_search_timed_out = False

            def __init__(self, index_path: str, settings: CorpusSearchSettings) -> None:
                del settings
                self.index_path = index_path

            def search(self, term: str, *, limit: int) -> list[SearchResult]:
                raise RuntimeError(term)

        self.assertEqual(
            search_indexed_corpora([], limit=5, settings=_search_settings()),
            [],
        )
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            results = search_indexed_corpora(
                [
                    IndexedCorpusSearchTask(
                        index_path=index_path,
                        label="broken",
                        terms=(TERM_WUSHI,),
                        searcher_cls=BrokenSearcher,  # type: ignore[arg-type]
                    ),
                    IndexedCorpusSearchTask(
                        index_path=index_path,
                        label="raising",
                        terms=(TERM_ZHUIJU,),
                        searcher_cls=RaisingSearcher,  # type: ignore[arg-type]
                    ),
                    IndexedCorpusSearchTask(
                        index_path=index_path,
                        label="empty",
                        terms=(),
                    ),
                ],
                limit=5,
                settings=_search_settings(),
            )

        self.assertEqual([(result.task.label, result.term) for result in results], [("broken", TERM_WUSHI), ("raising", TERM_ZHUIJU)])
        self.assertTrue(all(result.error is not None for result in results))

    def test_searcher_supports_immutable_read_connections(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(TERM_WUSHI, "A pragmatic example.")],
            )

            searcher = IndexedCorpusSearcher(index_path, _search_settings())
            results = searcher.search(TERM_WUSHI, limit=5)
            keys = searcher.corpus_keys()

        self.assertEqual(keys, ["general"])
        self.assertEqual(len(results), 1)

    def test_searcher_rejects_empty_or_missing_index_and_deduplicates_scored_results(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[
                    (TERM_WUSHI, "duplicate"),
                    (TERM_WUSHI, "duplicate"),
                    (TERM_ZHUIJU, "lower"),
                ],
            )
            searcher = IndexedCorpusSearcher(index_path, _search_settings())

            def scorer(example: Example, term: str) -> SearchResult | None:
                if term not in example.zh:
                    return None
                score = 99.0 if example.en == "duplicate" else 1.0
                return SearchResult(example, score, (example.en,))

            searcher.score_candidate = scorer
            results = searcher.search(TERM_WUSHI, limit=5)

            with self.assertRaises(ValueError):
                searcher.search("  ")
            with self.assertRaises(FileNotFoundError):
                IndexedCorpusSearcher(
                    Path(temp_dir) / "missing.sqlite3",
                    _search_settings(),
                ).corpus_keys()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].en, "duplicate")

    def test_searcher_marks_timeout_when_sqlite_interrupts_query(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(TERM_WUSHI, "A pragmatic example.")],
            )
            searcher = IndexedCorpusSearcher(
                index_path,
                _search_settings(query_timeout_seconds=0.1),
            )

            with (
                patch.object(corpus_index, "query_candidates", side_effect=sqlite3.OperationalError("interrupted")),
                patch("builtins.print") as mocked_print,
            ):
                self.assertEqual(searcher.search(TERM_WUSHI), [])
                self.assertTrue(searcher.last_search_timed_out)

            self.assertEqual(len(searcher.search(TERM_WUSHI)), 1)
            self.assertFalse(searcher.last_search_timed_out)

        mocked_print.assert_called_once()

    def test_beginner_keeps_rows_streamed_before_a_subquery_timeout(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(f"我每天学习{TERM_WUSHI}。", "I study every day.")],
            )
            now = corpus_index.time.monotonic()
            searcher = IndexedCorpusSearcher(
                index_path,
                CorpusSearchSettings(
                    candidate_limit=10,
                    query_timeout_seconds=0,
                    parallelism=1,
                    debug=False,
                    deadline_monotonic=now + 10,
                    query_deadline_monotonic=now + 1,
                    selection_policy="chinese_beginner_v1",
                ),
            )

            def interrupted_cursor(connection, *_args, **_kwargs):
                row = connection.execute("SELECT * FROM examples LIMIT 1").fetchone()
                yield row
                raise sqlite3.OperationalError("interrupted")

            with (
                patch.object(corpus_index, "_candidate_cursor", side_effect=interrupted_cursor),
                patch("builtins.print"),
            ):
                results = searcher.search(TERM_WUSHI)

            self.assertTrue(searcher.last_search_timed_out)
            self.assertEqual(searcher.last_candidate_count, 1)
            self.assertEqual(len(results), 1)
            self.assertIn(TERM_WUSHI, results[0].zh)

    def test_searcher_does_not_open_sqlite_after_request_deadline(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            index_path.touch()
            searcher = IndexedCorpusSearcher(
                index_path,
                _search_settings(deadline_monotonic=1.0),
            )

            with patch.object(corpus_index, "connect_immutable") as connect:
                self.assertEqual(searcher.search(TERM_WUSHI), [])

        self.assertTrue(searcher.last_search_timed_out)
        connect.assert_not_called()

    def test_searcher_stops_scoring_when_request_deadline_expires(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(TERM_WUSHI, "A pragmatic example.")],
            )
            searcher = IndexedCorpusSearcher(
                index_path,
                _search_settings(deadline_monotonic=10.0),
            )

            with patch.object(
                corpus_index.time,
                "monotonic",
                side_effect=(5.0, 5.0, 11.0),
            ):
                self.assertEqual(searcher.search(TERM_WUSHI), [])

        self.assertTrue(searcher.last_search_timed_out)

    def test_chinese_only_searcher_uses_chinese_only_scoring(self) -> None:
        searcher = ChineseOnlyIndexedCorpusSearcher("index.sqlite3", _search_settings())

        self.assertIs(searcher.score_candidate, corpus_index.score_chinese_only_example)

    def test_query_candidates_filters_by_corpus_and_query_mode(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(TERM_WUSHI, "A pragmatic example.")],
            )
            _append_index_rows(
                index_path,
                corpus_key="literary",
                corpus_name="literary corpus",
                rows=[(TERM_WUSHI, "A literary example.")],
            )
            connection = sqlite3.connect(index_path)
            connection.row_factory = sqlite3.Row
            try:
                self.assertEqual(corpus_index._query_mode(connection, TERM_WUSHI), "like_scan")
                rows = corpus_index.query_candidates(connection, TERM_WUSHI, ["literary"], 10)
                self.assertEqual([row["corpus_key"] for row in rows], ["literary"])
                self.assertEqual(corpus_index.metadata_value(connection, "missing"), None)
                example = corpus_index.row_to_example(rows[0])
            finally:
                connection.close()

        self.assertEqual(example.source, "literary")
        self.assertEqual(example.ref, "literary:2")

    def test_query_candidates_uses_short_cjk_index_for_two_character_terms(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            zh_path = root / "corpus.zh"
            en_path = root / "corpus.en"
            zh_path.write_text(
                f"\u9019\u500b\u4f8b\u53e5\u542b\u6709{TERM_KONGFU}\u9019\u500b\u8a5e\u3002\n"
                f"{_sentence_for(TERM_WUSHI)}\n",
                encoding="utf-8",
            )
            en_path.write_text("An empty-stomach example.\nA pragmatic example.\n", encoding="utf-8")
            store = CorpusStore(root)
            store.save_manifest(
                {
                    "general": InstalledCorpus(
                        key="general",
                        name="general corpus",
                        zh_path=str(zh_path),
                        en_path=str(en_path),
                        priority=10,
                        url="file://general",
                    )
                }
            )
            index_path = build_index(store)
            connection = sqlite3.connect(index_path)
            connection.row_factory = sqlite3.Row
            try:
                self.assertEqual(corpus_index._query_mode(connection, TERM_KONGFU), "short_cjk_terms")
                rows = corpus_index.query_candidates(connection, TERM_KONGFU, ["general"], 10)
            finally:
                connection.close()

        self.assertEqual(len(rows), 1)
        self.assertIn(TERM_KONGFU, rows[0]["zh"])

    def test_rebuild_short_cjk_terms_index_backfills_existing_index(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[(TERM_KONGFU, "An empty-stomach example.")],
            )

            stats = corpus_index.rebuild_short_cjk_terms_index(index_path, batch_size=1)
            connection = sqlite3.connect(index_path)
            connection.row_factory = sqlite3.Row
            try:
                mode = corpus_index._query_mode(connection, TERM_KONGFU)
                rows = corpus_index.query_candidates(connection, TERM_KONGFU, None, 10)
                metadata = dict(connection.execute("SELECT key, value FROM metadata").fetchall())
                compact_storage = corpus_index.short_cjk_terms_storage_is_compact(connection)
                legacy_index = _legacy_short_cjk_index(connection)
            finally:
                connection.close()

        self.assertEqual(stats.examples_seen, 1)
        self.assertGreater(stats.term_rows_inserted, 0)
        self.assertEqual(mode, "short_cjk_terms")
        self.assertEqual(len(rows), 1)
        self.assertEqual(metadata["schema_version"], "2")
        self.assertEqual(metadata["short_cjk_terms"], "1")
        self.assertTrue(compact_storage)
        self.assertIsNone(legacy_index)

    def test_rebuild_short_cjk_terms_index_reports_committed_progress(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "index.sqlite3"
            _write_test_index(
                index_path,
                corpus_key="general",
                corpus_name="general corpus",
                rows=[
                    (TERM_KONGFU, "An empty-stomach example."),
                    (TERM_WUSHI, "A pragmatic example."),
                ],
            )
            progress = []

            stats = corpus_index.rebuild_short_cjk_terms_index(
                index_path,
                batch_size=1,
                progress_callback=progress.append,
            )

        self.assertEqual([item.examples_seen for item in progress], [0, 1, 2])
        self.assertEqual([item.total_examples for item in progress], [2, 2, 2])
        self.assertEqual(progress[-1].term_rows_inserted, stats.term_rows_inserted)
        self.assertTrue(all(item.elapsed_seconds >= 0 for item in progress))

    def test_search_settings_validate_limits_and_control_debug_logging(self) -> None:
        with self.assertRaises(ValueError):
            _search_settings(candidate_limit=0)
        with self.assertRaises(ValueError):
            _search_settings(query_timeout_seconds=-0.1)
        with self.assertRaises(ValueError):
            _search_settings(parallelism=0)
        with self.assertRaises(ValueError):
            _search_settings(deadline_monotonic=-1)

        with patch("builtins.print") as mocked_print:
            corpus_index._debug_log(True, "message")
        mocked_print.assert_called_once()
        with patch("builtins.print") as mocked_print:
            corpus_index._debug_log(False, "message")
        mocked_print.assert_not_called()

        self.assertEqual(corpus_index._log_text("\u95dc\u9375"), "\\u95dc\\u9375")

    def test_main_builds_index_from_cli_arguments(self) -> None:
        with (
            patch.object(corpus_index, "CorpusStore", return_value="store") as mocked_store,
            patch.object(corpus_index, "build_index", return_value=Path("idx.sqlite3")) as mocked_build,
            patch("sys.argv", ["index", "--store", "root", "--index", "custom.sqlite3", "--corpus", "general"]),
            patch("builtins.print") as mocked_print,
        ):
            corpus_index.main()

        mocked_store.assert_called_once_with("root")
        mocked_build.assert_called_once_with("store", index_path="custom.sqlite3", corpus_keys=["general"])
        mocked_print.assert_called_once_with(Path("idx.sqlite3"))


def _write_test_index(
    index_path: Path,
    *,
    corpus_key: str,
    corpus_name: str,
    rows: list[tuple[str, str]],
) -> None:
    connection = sqlite3.connect(index_path)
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
        connection.execute("INSERT INTO metadata(key, value) VALUES ('fts_trigram', '0')")
        for line_no, (term, translation) in enumerate(rows, start=1):
            connection.execute(
                """
                INSERT INTO examples(corpus_key, corpus_name, line_no, zh, en)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    corpus_key,
                    corpus_name,
                    line_no,
                    _sentence_for(term),
                    translation,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def _append_index_rows(
    index_path: Path,
    *,
    corpus_key: str,
    corpus_name: str,
    rows: list[tuple[str, str]],
) -> None:
    connection = sqlite3.connect(index_path)
    try:
        current_max = connection.execute("SELECT COALESCE(MAX(line_no), 0) FROM examples").fetchone()[0]
        for offset, (term, translation) in enumerate(rows, start=1):
            connection.execute(
                """
                INSERT INTO examples(corpus_key, corpus_name, line_no, zh, en)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    corpus_key,
                    corpus_name,
                    current_max + offset,
                    _sentence_for(term),
                    translation,
                ),
            )
        connection.commit()
    finally:
        connection.close()


def _sentence_for(term: str) -> str:
    return f"\u9019\u500b\u4f8b\u53e5\u6e05\u695a\u5730\u4f7f\u7528{term}\u9019\u500b\u8a5e\u3002"


def _legacy_short_cjk_index(connection: sqlite3.Connection) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'index' AND name = 'idx_short_cjk_terms_term'
        """
    ).fetchone()


if __name__ == "__main__":
    unittest.main()
