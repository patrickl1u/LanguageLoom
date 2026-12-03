from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
import sqlite3
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from .corpora import AlignedTextCorpus
from .models import Example, SearchResult
from .scoring import score_chinese_only_example, score_example, score_beginner_example
from anki_builder_app.content.examples.beginner import (
    BeginnerExamplePolicy, INITIAL_BEGINNER_POLICY, BEGINNER_SELECTION_POLICY,
)
from .sqlite import connect_immutable
from .store import CorpusStore


SCHEMA_VERSION = 2
DEFAULT_CANDIDATE_LIMIT = 100_000
DEFAULT_QUERY_TIMEOUT_SECONDS = 0.0
DEFAULT_SEARCH_PARALLELISM = 1
SHORT_CJK_TERMS_METADATA_KEY = "short_cjk_terms"
SHORT_CJK_TERM_LENGTH = 2
SHORT_CJK_TERM_INSERT_BATCH_SIZE = 10_000


@dataclass(frozen=True)
class CorpusSearchSettings:
    """Explicit runtime limits and diagnostics for indexed corpus search."""

    candidate_limit: int
    query_timeout_seconds: float
    parallelism: int
    debug: bool
    deadline_monotonic: float = 0.0
    query_deadline_monotonic: float = 0.0
    selection_policy: str = "standard"
    beginner_policy: BeginnerExamplePolicy = INITIAL_BEGINNER_POLICY

    def __post_init__(self) -> None:
        if self.selection_policy not in {"standard", BEGINNER_SELECTION_POLICY}:
            raise ValueError("unsupported corpus selection policy")
        if self.candidate_limit < 1:
            raise ValueError("candidate_limit must be at least 1")
        if self.query_timeout_seconds < 0:
            raise ValueError("query_timeout_seconds cannot be negative")
        if self.parallelism < 1:
            raise ValueError("parallelism must be at least 1")
        if self.deadline_monotonic < 0:
            raise ValueError("deadline_monotonic cannot be negative")
        if self.query_deadline_monotonic < 0:
            raise ValueError("query_deadline_monotonic cannot be negative")


def default_index_path(store: CorpusStore) -> Path:
    return store.root / "index.sqlite3"


def build_index(
    store: CorpusStore,
    *,
    index_path: str | Path | None = None,
    corpus_keys: list[str] | None = None,
) -> Path:
    path = Path(index_path) if index_path else default_index_path(store)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()

    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute(
            """
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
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
        connection.execute("CREATE INDEX idx_examples_corpus ON examples(corpus_key)")
        create_short_cjk_terms_table(connection)
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )

        fts_available = create_fts_table(connection)
        installed = store.load_manifest()
        selected = {
            key: value
            for key, value in installed.items()
            if corpus_keys is None or key in corpus_keys
        }
        for corpus_key, installed_corpus in selected.items():
            corpus = AlignedTextCorpus(
                installed_corpus.zh_path,
                installed_corpus.en_path,
                name=installed_corpus.name,
            )
            rows: list[tuple[str, str, int, str, str]] = []
            fts_rows: list[tuple[int, str]] = []
            for line_no, example in enumerate(corpus.iter_examples(), start=1):
                rows.append(
                    (
                        corpus_key,
                        installed_corpus.name,
                        line_no,
                        example.zh,
                        example.en,
                    )
                )
                if len(rows) >= 10_000:
                    first_id = insert_rows(connection, rows)
                    insert_short_cjk_terms_for_rows(connection, first_id, rows)
                    if fts_available:
                        fts_rows.extend(
                            (first_id + offset, row[3])
                            for offset, row in enumerate(rows)
                        )
                        insert_fts_rows(connection, fts_rows)
                        fts_rows.clear()
                    rows.clear()
            if rows:
                first_id = insert_rows(connection, rows)
                insert_short_cjk_terms_for_rows(connection, first_id, rows)
                if fts_available:
                    fts_rows.extend(
                        (first_id + offset, row[3])
                        for offset, row in enumerate(rows)
                    )
                    insert_fts_rows(connection, fts_rows)

        connection.execute(
            "INSERT INTO metadata(key, value) VALUES ('fts_trigram', ?)",
            ("1" if fts_available else "0",),
        )
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES (?, '1')",
            (SHORT_CJK_TERMS_METADATA_KEY,),
        )
        connection.commit()
    finally:
        connection.close()
    return path


def create_fts_table(connection: sqlite3.Connection) -> bool:
    try:
        connection.execute(
            """
            CREATE VIRTUAL TABLE examples_fts
            USING fts5(zh, content='examples', content_rowid='id', tokenize='trigram')
            """
        )
    except sqlite3.OperationalError:
        return False
    return True


def insert_rows(connection: sqlite3.Connection, rows: list[tuple[str, str, int, str, str]]) -> int:
    cursor = connection.executemany(
        """
        INSERT INTO examples(corpus_key, corpus_name, line_no, zh, en)
        VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )
    last_id = cursor.lastrowid or connection.execute("SELECT last_insert_rowid()").fetchone()[0]
    return int(last_id) - len(rows) + 1


def insert_fts_rows(connection: sqlite3.Connection, rows: list[tuple[int, str]]) -> None:
    connection.executemany("INSERT INTO examples_fts(rowid, zh) VALUES (?, ?)", rows)


def create_short_cjk_terms_table(connection: sqlite3.Connection) -> None:
    """Create the auxiliary exact-match index for two-character CJK terms."""

    connection.execute(
        """
        CREATE TABLE short_cjk_terms (
            term TEXT NOT NULL,
            example_id INTEGER NOT NULL,
            PRIMARY KEY (term, example_id)
        ) WITHOUT ROWID
        """
    )


def insert_short_cjk_terms_for_rows(
    connection: sqlite3.Connection,
    first_id: int,
    rows: list[tuple[str, str, int, str, str]],
) -> int:
    """Insert short CJK term rows for a batch of inserted example rows."""

    example_texts = ((first_id + offset, row[3]) for offset, row in enumerate(rows))
    return insert_short_cjk_term_rows(connection, example_texts)


def insert_short_cjk_term_rows(
    connection: sqlite3.Connection,
    example_texts: Iterable[tuple[int, str]],
    *,
    batch_size: int = SHORT_CJK_TERM_INSERT_BATCH_SIZE,
) -> int:
    """Insert short CJK term rows for ``(example_id, zh_text)`` pairs."""

    inserted = 0
    pending: list[tuple[str, int]] = []
    for example_id, text in example_texts:
        for term in short_cjk_terms_for_text(text):
            pending.append((term, example_id))
            if len(pending) >= batch_size:
                connection.executemany(
                    "INSERT INTO short_cjk_terms(term, example_id) VALUES (?, ?)",
                    pending,
                )
                inserted += len(pending)
                pending.clear()
    if pending:
        connection.executemany(
            "INSERT INTO short_cjk_terms(term, example_id) VALUES (?, ?)",
            pending,
        )
        inserted += len(pending)
    return inserted


def short_cjk_terms_for_text(text: str) -> tuple[str, ...]:
    """Return distinct two-character CJK terms present in insertion order."""

    terms: list[str] = []
    seen: set[str] = set()
    for index in range(len(text) - SHORT_CJK_TERM_LENGTH + 1):
        term = text[index:index + SHORT_CJK_TERM_LENGTH]
        if term in seen or not is_short_cjk_term(term):
            continue
        seen.add(term)
        terms.append(term)
    return tuple(terms)


def is_short_cjk_term(term: str) -> bool:
    """Return whether the search term is supported by the short CJK index."""

    return len(term) == SHORT_CJK_TERM_LENGTH and all(_is_cjk_char(char) for char in term)


def _is_cjk_char(char: str) -> bool:
    return "\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff"


class IndexedCorpusSearcher:
    def __init__(self, index_path: str | Path, settings: CorpusSearchSettings) -> None:
        self.index_path = Path(index_path)
        self.settings = settings
        self.score_candidate: Callable[[Example, str], SearchResult | None] = score_example
        self.last_search_timed_out = False
        self.last_candidate_count = 0
        self.last_candidate_id = 0

    def corpus_keys(self) -> list[str]:
        """Return corpus keys in insertion order for source-balanced searches."""

        if not self.index_path.exists():
            raise FileNotFoundError(f"Index not found: {self.index_path}")
        connection = connect_immutable(self.index_path)
        connection.row_factory = sqlite3.Row
        deadline = _search_deadline(self.settings)
        if deadline:
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        try:
            # Seek over the covering (corpus_key, implicit rowid) index instead
            # of scanning every row with GROUP BY/MIN on multi-gigabyte indexes.
            rows = []
            previous: str | None = None
            while True:
                if deadline and time.monotonic() >= deadline:
                    raise TimeoutError("corpus inventory deadline exceeded")
                row = connection.execute(
                    "SELECT corpus_key, id AS first_id FROM examples "
                    + ("WHERE corpus_key > ? " if previous is not None else "")
                    + "ORDER BY corpus_key, id LIMIT 1",
                    (previous,) if previous is not None else (),
                ).fetchone()
                if row is None:
                    break
                rows.append(row)
                previous = str(row["corpus_key"])
            rows.sort(key=lambda row: row["first_id"])
        finally:
            connection.close()
        return [str(row["corpus_key"]) for row in rows]

    def search(
        self,
        term: str,
        *,
        limit: int = 10,
        corpus_keys: list[str] | None = None,
        after_id: int = 0,
    ) -> list[SearchResult]:
        term = term.strip()
        if not term:
            raise ValueError("Search term cannot be empty.")
        if not self.index_path.exists():
            raise FileNotFoundError(f"Index not found: {self.index_path}")

        self.last_search_timed_out = False
        self.last_candidate_count = 0
        self.last_candidate_id = after_id
        candidate_limit_value = self.settings.candidate_limit
        timeout_seconds = self.settings.query_timeout_seconds
        deadline = _search_deadline(self.settings)
        effective_timeout_seconds = (
            max(0.0, deadline - time.monotonic()) if deadline else 0.0
        )
        if deadline and time.monotonic() >= deadline:
            self.last_search_timed_out = True
            _debug_log(
                self.settings.debug,
                "search skipped after deadline "
                f"index={self.index_path.name} term={_log_text(term)!r}",
            )
            return []
        connection = connect_immutable(self.index_path)
        connection.row_factory = sqlite3.Row
        if deadline:
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 10_000)
        query_start = time.perf_counter()
        try:
            _debug_log(
                self.settings.debug,
                "search start "
                f"index={self.index_path.name} term={_log_text(term)!r} "
                f"mode={_query_mode(connection, term)} limit={limit} "
                f"candidate_limit={candidate_limit_value} timeout={timeout_seconds:g} "
                f"corpus_keys={corpus_keys or []}"
            )
            rows: list[sqlite3.Row] = []
            try:
                if self.settings.selection_policy == BEGINNER_SELECTION_POLICY:
                    cursor = _candidate_cursor(connection, term, corpus_keys, candidate_limit_value, narrow_corpus_range=True, after_id=after_id)
                    if cursor is not None:
                        for row in cursor:
                            rows.append(row)
                else:
                    rows = query_candidates(connection, term, corpus_keys, candidate_limit_value)
            except sqlite3.OperationalError as exc:
                if deadline and "interrupted" in str(exc).lower():
                    self.last_search_timed_out = True
                    print(
                        f"  [corpus] query timed out after "
                        f"{effective_timeout_seconds:g}s "
                        f"for {_log_text(term)!r} in {self.index_path.name}",
                        flush=True,
                    )
                    if self.settings.selection_policy != BEGINNER_SELECTION_POLICY:
                        rows = []
                    _debug_log(
                        self.settings.debug,
                        "query timeout "
                        f"index={self.index_path.name} term={_log_text(term)!r} "
                        f"seconds={time.perf_counter() - query_start:.3f}"
                    )
                else:
                    raise
        finally:
            if deadline:
                connection.set_progress_handler(None, 0)
            connection.close()
        _debug_log(
            self.settings.debug,
            "query done "
            f"index={self.index_path.name} term={_log_text(term)!r} "
            f"rows={len(rows)} seconds={time.perf_counter() - query_start:.3f}"
        )

        self.last_candidate_count = len(rows)
        if rows:
            self.last_candidate_id = int(rows[-1]["id"])

        score_start = time.perf_counter()
        score_deadline = (
            self.settings.deadline_monotonic
            if self.settings.selection_policy == BEGINNER_SELECTION_POLICY
            and self.settings.query_deadline_monotonic
            else deadline
        )
        results: list[SearchResult] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            if score_deadline and time.monotonic() >= score_deadline:
                self.last_search_timed_out = True
                _debug_log(
                    self.settings.debug,
                    "score timeout "
                    f"index={self.index_path.name} term={_log_text(term)!r} "
                    f"scored={len(results)}",
                )
                break
            example = row_to_example(row)
            result = (
                score_beginner_example(example, term, policy=self.settings.beginner_policy,
                                       monolingual=isinstance(self, ChineseOnlyIndexedCorpusSearcher))
                if self.settings.selection_policy == BEGINNER_SELECTION_POLICY
                else self.score_candidate(example, term)
            )
            if result is None:
                continue
            key = (result.zh, result.en)
            if key in seen:
                continue
            seen.add(key)
            results.append(result)

        results.sort(key=lambda item: item.score, reverse=True)
        _debug_log(
            self.settings.debug,
            "score done "
            f"index={self.index_path.name} term={_log_text(term)!r} "
            f"scored={len(results)} returned={min(len(results), limit)} "
            f"seconds={time.perf_counter() - score_start:.3f}"
        )
        return results[:limit]


class ChineseOnlyIndexedCorpusSearcher(IndexedCorpusSearcher):
    """Search an indexed monolingual Chinese corpus with Chinese-only scoring."""

    def __init__(self, index_path: str | Path, settings: CorpusSearchSettings) -> None:
        super().__init__(index_path, settings)
        self.score_candidate = score_chinese_only_example


@dataclass(frozen=True)
class IndexedCorpusSearchTask:
    index_path: Path
    label: str
    terms: tuple[str, ...]
    searcher_cls: type[IndexedCorpusSearcher] = IndexedCorpusSearcher


@dataclass(frozen=True)
class IndexedCorpusTermSearchResult:
    task: IndexedCorpusSearchTask
    term: str
    matches: list[SearchResult]
    error: Exception | None = None
    timed_out: bool = False


@dataclass(frozen=True)
class ShortCjkTermIndexStats:
    """Counters from rebuilding the auxiliary short CJK term index."""

    examples_seen: int
    term_rows_inserted: int


@dataclass(frozen=True)
class ShortCjkTermIndexProgress:
    """Committed progress from rebuilding the auxiliary short CJK index."""

    examples_seen: int
    total_examples: int
    term_rows_inserted: int
    elapsed_seconds: float


def search_indexed_corpora(
    tasks: list[IndexedCorpusSearchTask],
    *,
    limit: int,
    settings: CorpusSearchSettings,
) -> list[IndexedCorpusTermSearchResult]:
    """Search independent corpus indexes, optionally in parallel.

    Each task owns one SQLite database and searches its terms sequentially. This
    permits source-level fan-out without running multiple heavy scans against
    the same database file at the same time.
    """

    task_list = [task for task in tasks if task.terms]
    if not task_list:
        return []

    worker_count = min(len(task_list), settings.parallelism)
    if worker_count <= 1:
        results: list[IndexedCorpusTermSearchResult] = []
        for index, task in enumerate(task_list):
            task_settings = settings
            if (
                settings.selection_policy == BEGINNER_SELECTION_POLICY
                and settings.deadline_monotonic
                and any(len(term) == 1 and _is_cjk_char(term) for term in task.terms)
            ):
                # A one-character LIKE scan can consume the whole request.
                # Give each remaining index a share of the time still available.
                now = time.monotonic()
                remaining_tasks = len(task_list) - index
                task_settings = replace(
                    settings,
                    query_deadline_monotonic=now + max(0.0, settings.deadline_monotonic - now) / remaining_tasks,
                )
            results.extend(_run_indexed_corpus_search_task(task, limit, task_settings))
        return results

    _debug_log(settings.debug, f"batch search start tasks={len(task_list)} workers={worker_count}")
    ordered_results: list[list[IndexedCorpusTermSearchResult] | None] = [None] * len(task_list)
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {
            executor.submit(_run_indexed_corpus_search_task, task, limit, settings): index
            for index, task in enumerate(task_list)
        }
        for future in as_completed(futures):
            index = futures[future]
            task = task_list[index]
            try:
                ordered_results[index] = future.result()
            except Exception as exc:
                ordered_results[index] = [
                    IndexedCorpusTermSearchResult(task, term, [], exc)
                    for term in task.terms
                ]

    _debug_log(settings.debug, "batch search done")
    return [
        result
        for task_results in ordered_results
        if task_results is not None
        for result in task_results
    ]


def _run_indexed_corpus_search_task(
    task: IndexedCorpusSearchTask,
    limit: int,
    settings: CorpusSearchSettings,
) -> list[IndexedCorpusTermSearchResult]:
    try:
        searcher = task.searcher_cls(str(task.index_path), settings)
    except Exception as exc:
        return [
            IndexedCorpusTermSearchResult(task, term, [], exc)
            for term in task.terms
        ]

    results: list[IndexedCorpusTermSearchResult] = []
    if settings.selection_policy == BEGINNER_SELECTION_POLICY:
        index_deadline = settings.query_deadline_monotonic or settings.deadline_monotonic
        slice_single_character = bool(
            index_deadline
            and any(len(term) == 1 and _is_cjk_char(term) for term in task.terms)
        )
        # One index worker owns all subcorpus searches; no extra thread fan-out.
        try:
            keys = searcher.corpus_keys()
        except Exception as exc:
            timed_out = bool(index_deadline and time.monotonic() >= index_deadline)
            return [IndexedCorpusTermSearchResult(task, term, [], None if timed_out else exc, timed_out) for term in task.terms]
        keys.sort(key=lambda key: -settings.beginner_policy.prior(f"{key}:"))
        pending = [(term, key, 0) for key in keys for term in task.terms]
        remaining = settings.candidate_limit
        while pending and remaining > 0:
            backfill = []
            for position, (term, key, after_id) in enumerate(pending):
                if remaining <= 0:
                    break
                share = max(1, remaining // (len(pending) - position))
                query_deadline = index_deadline
                if slice_single_character:
                    now = time.monotonic()
                    remaining_queries = len(pending) - position
                    query_deadline = now + max(0.0, index_deadline - now) / remaining_queries
                searcher.settings = replace(settings, candidate_limit=share, query_deadline_monotonic=query_deadline)
                try:
                    matches = searcher.search(term, limit=limit, corpus_keys=[key], after_id=after_id)
                except Exception as exc:
                    results.append(IndexedCorpusTermSearchResult(task, term, [], exc))
                    remaining -= share
                else:
                    remaining -= searcher.last_candidate_count
                    results.append(IndexedCorpusTermSearchResult(task, term, matches, timed_out=searcher.last_search_timed_out))
                    if searcher.last_search_timed_out:
                        if not slice_single_character or time.monotonic() >= index_deadline:
                            return results
                        continue
                    if searcher.last_candidate_count == share:
                        backfill.append((term, key, searcher.last_candidate_id))
            # Empty later corpora must not strand unused budget. Resume only
            # full pages, after their last raw row, within the original cap.
            pending = backfill
        return results
    for term in task.terms:
        try:
            matches = searcher.search(term, limit=limit)
        except Exception as exc:
            results.append(IndexedCorpusTermSearchResult(task, term, [], exc))
        else:
            results.append(
                IndexedCorpusTermSearchResult(
                    task,
                    term,
                    matches,
                    timed_out=searcher.last_search_timed_out,
                )
            )
    return results


def _search_deadline(settings: CorpusSearchSettings) -> float:
    """Return the earliest configured per-search or request deadline."""

    deadline = settings.deadline_monotonic
    if settings.query_deadline_monotonic and (
        not deadline or settings.query_deadline_monotonic < deadline
    ):
        deadline = settings.query_deadline_monotonic
    if settings.query_timeout_seconds > 0:
        query_deadline = time.monotonic() + settings.query_timeout_seconds
        if not deadline or query_deadline < deadline:
            deadline = query_deadline
    return deadline


def query_candidates(
    connection: sqlite3.Connection,
    term: str,
    corpus_keys: list[str] | None,
    candidate_limit: int,
    *,
    narrow_corpus_range: bool = False,
    after_id: int = 0,
) -> list[sqlite3.Row]:
    cursor = _candidate_cursor(
        connection, term, corpus_keys, candidate_limit,
        narrow_corpus_range=narrow_corpus_range, after_id=after_id,
    )
    return cursor.fetchall() if cursor is not None else []


def iter_query_candidates(
    connection: sqlite3.Connection,
    term: str,
    corpus_keys: list[str] | None,
    candidate_limit: int,
    *,
    narrow_corpus_range: bool = False,
    after_id: int = 0,
) -> Iterable[sqlite3.Row]:
    """Yield captured rows before an interrupted offline query stops iteration."""

    cursor = _candidate_cursor(
        connection, term, corpus_keys, candidate_limit,
        narrow_corpus_range=narrow_corpus_range, after_id=after_id,
    )
    return cursor if cursor is not None else ()


def _candidate_cursor(
    connection: sqlite3.Connection,
    term: str,
    corpus_keys: list[str] | None,
    candidate_limit: int,
    *,
    narrow_corpus_range: bool = False,
    after_id: int = 0,
) -> sqlite3.Cursor | None:
    """Expose rows incrementally so Beginner can keep rows before an interrupt."""

    params: list[object] = []
    corpus_clause = ""
    if corpus_keys:
        placeholders = ", ".join("?" for _ in corpus_keys)
        corpus_clause = f" AND e.corpus_key IN ({placeholders})"
        params.extend(corpus_keys)

    if is_short_cjk_term(term) and short_cjk_terms_available(connection):
        range_clause = ""
        range_params: list[int] = []
        if narrow_corpus_range and corpus_keys and len(corpus_keys) == 1:
            # The corpus index includes rowid. Two seeks bound the term-index
            # scan even when earlier corpora contain millions of this term.
            first = connection.execute(
                "SELECT id FROM examples WHERE corpus_key = ? ORDER BY id LIMIT 1", corpus_keys,
            ).fetchone()
            last = connection.execute(
                "SELECT id FROM examples WHERE corpus_key = ? ORDER BY id DESC LIMIT 1", corpus_keys,
            ).fetchone()
            if first is None or last is None:
                return None
            range_clause = " AND s.example_id BETWEEN ? AND ?"
            range_params = [int(first[0]), int(last[0])]
        if after_id:
            range_clause += " AND s.example_id > ?"
            range_params.append(after_id)
        sql = f"""
            SELECT e.*
            FROM short_cjk_terms s
            JOIN examples e ON e.id = s.example_id
            WHERE s.term = ?{corpus_clause}{range_clause}
            ORDER BY s.example_id
            LIMIT ?
        """
        return connection.execute(sql, [term, *params, *range_params, candidate_limit])

    if after_id:
        corpus_clause += " AND e.id > ?"
        params.append(after_id)
    order_clause = " ORDER BY e.id" if narrow_corpus_range else ""
    fts_enabled = metadata_value(connection, "fts_trigram") == "1"
    if fts_enabled and len(term) >= 3:
        sql = f"""
            SELECT e.*
            FROM examples_fts f
            JOIN examples e ON e.id = f.rowid
            WHERE examples_fts MATCH ?{corpus_clause}{order_clause}
            LIMIT ?
        """
        return connection.execute(sql, [term, *params, candidate_limit])

    sql = f"""
        SELECT e.*
        FROM examples e
        WHERE e.zh LIKE ?{corpus_clause}{order_clause}
        LIMIT ?
    """
    return connection.execute(sql, [f"%{term}%", *params, candidate_limit])


def _query_mode(connection: sqlite3.Connection, term: str) -> str:
    if is_short_cjk_term(term) and short_cjk_terms_available(connection):
        return "short_cjk_terms"
    if metadata_value(connection, "fts_trigram") == "1" and len(term) >= 3:
        return "fts_trigram"
    return "like_scan"


def _debug_log(enabled: bool, message: str) -> None:
    if enabled:
        print(f"  [corpus-debug] {message}", flush=True)


def _log_text(value: str) -> str:
    return value.encode("unicode_escape", errors="backslashreplace").decode("ascii")


def metadata_value(connection: sqlite3.Connection, key: str) -> str | None:
    row = connection.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def short_cjk_terms_available(connection: sqlite3.Connection) -> bool:
    """Return whether this corpus index has a populated short CJK term table."""

    if metadata_value(connection, SHORT_CJK_TERMS_METADATA_KEY) != "1":
        return False
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = 'short_cjk_terms'
        """
    ).fetchone()
    return row is not None


def short_cjk_terms_storage_is_compact(connection: sqlite3.Connection) -> bool:
    """Return whether the short-CJK table uses the compact keyed layout."""

    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_master
        WHERE type = 'table' AND name = 'short_cjk_terms'
        """
    ).fetchone()
    if row is None:
        return False
    sql = str(row[0] or "")
    normalized = " ".join(sql.upper().split())
    return "PRIMARY KEY (TERM, EXAMPLE_ID)" in normalized and "WITHOUT ROWID" in normalized


def rebuild_short_cjk_terms_index(
    index_path: str | Path,
    *,
    batch_size: int = 10_000,
    progress_callback: Callable[[ShortCjkTermIndexProgress], None] | None = None,
) -> ShortCjkTermIndexStats:
    """Rebuild the short CJK term index for an existing corpus SQLite file."""

    path = Path(index_path)
    if not path.exists():
        raise FileNotFoundError(f"Index not found: {path}")

    connection = sqlite3.connect(path)
    try:
        # Backfills run on a private staging database. WAL can grow without
        # recycling while the long examples scan is active, so use rollback
        # journaling for bounded transient disk usage.
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("DROP INDEX IF EXISTS idx_short_cjk_terms_term")
        connection.execute("DROP TABLE IF EXISTS short_cjk_terms")
        create_short_cjk_terms_table(connection)

        total_examples = int(connection.execute("SELECT COUNT(*) FROM examples").fetchone()[0])
        started_at = time.monotonic()
        examples_seen = 0
        term_rows_inserted = 0

        def report_progress() -> None:
            if progress_callback is None:
                return
            progress_callback(
                ShortCjkTermIndexProgress(
                    examples_seen=examples_seen,
                    total_examples=total_examples,
                    term_rows_inserted=term_rows_inserted,
                    elapsed_seconds=time.monotonic() - started_at,
                )
            )

        report_progress()
        batch: list[tuple[int, str]] = []
        rows = connection.execute("SELECT id, zh FROM examples ORDER BY id")
        for example_id, text in rows:
            examples_seen += 1
            batch.append((int(example_id), str(text)))
            if len(batch) >= batch_size:
                term_rows_inserted += insert_short_cjk_term_rows(connection, batch)
                connection.commit()
                batch.clear()
                report_progress()
        if batch:
            term_rows_inserted += insert_short_cjk_term_rows(connection, batch)
            connection.commit()
            report_progress()

        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, '1')",
            (SHORT_CJK_TERMS_METADATA_KEY,),
        )
        connection.execute(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        connection.commit()
    finally:
        connection.close()

    return ShortCjkTermIndexStats(
        examples_seen=examples_seen,
        term_rows_inserted=term_rows_inserted,
    )


def row_to_example(row: sqlite3.Row) -> Example:
    return Example(
        zh=row["zh"],
        en=row["en"],
        # source=row["corpus_name"],
        source=row["corpus_name"].split()[0],
        ref=f"{row['corpus_key']}:{row['line_no']}",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a local SQLite corpus index.")
    parser.add_argument(
        "--backfill-short-cjk-terms",
        metavar="INDEX",
        help="Rebuild the short CJK term lookup table in an existing index.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=10_000,
        help="SQLite batch size for short-term backfills.",
    )
    parser.add_argument("--store", default="data", help="Local corpus store directory.")
    parser.add_argument("--index", help="Index path. Defaults to data/index.sqlite3.")
    parser.add_argument(
        "--corpus",
        action="append",
        default=[],
        help="Installed corpus key to include. Defaults to all installed corpora.",
    )
    args = parser.parse_args()

    if args.backfill_short_cjk_terms:
        stats = rebuild_short_cjk_terms_index(
            args.backfill_short_cjk_terms,
            batch_size=max(1, args.batch_size),
        )
        print(
            f"{args.backfill_short_cjk_terms}: "
            f"examples={stats.examples_seen} short_cjk_terms={stats.term_rows_inserted}"
        )
        return

    store = CorpusStore(args.store)
    path = build_index(store, index_path=args.index, corpus_keys=args.corpus or None)
    print(path)


if __name__ == "__main__":
    main()
