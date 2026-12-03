"""Build a Chinese-only SQLite corpus index from a zhwiki XML dump."""

from __future__ import annotations

import argparse
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

from scripts import WORKSPACE_ROOT

from anki_builder_app.content.corpora.index import (
    SHORT_CJK_TERMS_METADATA_KEY,
    create_fts_table,
    create_short_cjk_terms_table,
    insert_fts_rows,
    insert_rows,
    insert_short_cjk_terms_for_rows,
)
from scripts.analyze_zhwiki_dump import (
    DEFAULT_DUMP_PATH,
    clean_wiki_text,
    extract_sentences,
    is_disambiguation,
    iter_wiki_pages,
    reject_sentence,
)


DEFAULT_INDEX_PATH = WORKSPACE_ROOT / "data" / "corpora" / "zhwiki_index.sqlite3"
SCHEMA_VERSION = "2"
CORPUS_KEY = "zhwiki"
CORPUS_NAME = "zhwiki"


@dataclass
class BuildStats:
    """Counters collected while building the zhwiki index."""

    pages_seen: int = 0
    articles_seen: int = 0
    redirects_skipped: int = 0
    disambiguation_skipped: int = 0
    candidate_sentences: int = 0
    rejected_sentences: int = 0
    inserted_sentences: int = 0


def main() -> int:
    """Build the zhwiki SQLite index and print progress."""
    args = parse_args()
    dump_path = Path(args.dump)
    index_path = Path(args.index)
    if not dump_path.exists():
        print(f"Dump not found: {dump_path}")
        return 1
    if index_path.exists() and not args.replace:
        print(f"Index already exists: {index_path}")
        print("Pass --replace to rebuild it.")
        return 1

    start = perf_counter()
    stats = build_zhwiki_index(
        dump_path,
        index_path=index_path,
        max_pages=args.max_pages or None,
        max_articles=args.max_articles or None,
        batch_size=args.batch_size,
        progress_every=args.progress_every,
        replace=args.replace,
    )
    elapsed = perf_counter() - start
    print_summary(index_path, stats, elapsed)
    return 0


def parse_args() -> argparse.Namespace:
    """Return command-line arguments for the zhwiki index builder."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", default=str(DEFAULT_DUMP_PATH), help="Path to zhwiki XML .bz2 dump.")
    parser.add_argument("--index", default=str(DEFAULT_INDEX_PATH), help="SQLite index path to write.")
    parser.add_argument("--replace", action="store_true", help="Replace an existing index.")
    parser.add_argument("--max-pages", type=int, default=0, help="Optional XML page scan limit. 0 means no limit.")
    parser.add_argument("--max-articles", type=int, default=0, help="Optional article limit. 0 means no limit.")
    parser.add_argument("--batch-size", type=int, default=10_000, help="SQLite insert batch size.")
    parser.add_argument("--progress-every", type=int, default=1_000, help="Print progress every N articles.")
    return parser.parse_args()


def build_zhwiki_index(
    dump_path: Path,
    *,
    index_path: Path,
    max_pages: int | None,
    max_articles: int | None,
    batch_size: int,
    progress_every: int,
    replace: bool,
) -> BuildStats:
    """Create a zhwiki sentence index using blank English fields."""
    index_path.parent.mkdir(parents=True, exist_ok=True)
    if replace and index_path.exists():
        index_path.unlink()

    connection = sqlite3.connect(index_path)
    try:
        initialise_schema(connection)
        fts_available = create_fts_table(connection)
        stats = BuildStats()
        rows: list[tuple[str, str, int, str, str]] = []
        fts_rows: list[tuple[int, str]] = []

        for page in iter_wiki_pages(dump_path):
            stats.pages_seen += 1
            if max_pages is not None and stats.pages_seen > max_pages:
                break
            if page.namespace != "0":
                continue
            if page.is_redirect:
                stats.redirects_skipped += 1
                continue
            if is_disambiguation(page.title, page.text):
                stats.disambiguation_skipped += 1
                continue

            stats.articles_seen += 1
            add_page_rows(page.text, stats, rows)
            if len(rows) >= batch_size:
                flush_rows(connection, rows, fts_rows, fts_available)
            maybe_print_progress(stats, progress_every)
            if max_articles is not None and stats.articles_seen >= max_articles:
                break

        if rows:
            flush_rows(connection, rows, fts_rows, fts_available)
        write_metadata(connection, fts_available)
        connection.commit()
    finally:
        connection.close()
    return stats


def initialise_schema(connection: sqlite3.Connection) -> None:
    """Create the zhwiki index schema."""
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


def add_page_rows(
    raw_text: str,
    stats: BuildStats,
    rows: list[tuple[str, str, int, str, str]],
) -> None:
    """Append clean zhwiki sentence rows extracted from one article."""
    cleaned = clean_wiki_text(raw_text)
    for sentence in extract_sentences(cleaned):
        stats.candidate_sentences += 1
        if reject_sentence(sentence):
            stats.rejected_sentences += 1
            continue
        stats.inserted_sentences += 1
        rows.append((CORPUS_KEY, CORPUS_NAME, stats.inserted_sentences, sentence, ""))


def flush_rows(
    connection: sqlite3.Connection,
    rows: list[tuple[str, str, int, str, str]],
    fts_rows: list[tuple[int, str]],
    fts_available: bool,
) -> None:
    """Insert pending examples and FTS rows into SQLite."""
    first_id = insert_rows(connection, rows)
    insert_short_cjk_terms_for_rows(connection, first_id, rows)
    if fts_available:
        fts_rows.extend((first_id + offset, row[3]) for offset, row in enumerate(rows))
        insert_fts_rows(connection, fts_rows)
        fts_rows.clear()
    connection.commit()
    rows.clear()


def write_metadata(connection: sqlite3.Connection, fts_available: bool) -> None:
    """Write index metadata."""
    rows = {
        "schema_version": SCHEMA_VERSION,
        "corpus_key": CORPUS_KEY,
        "chinese_only": "1",
        "fts_trigram": "1" if fts_available else "0",
        SHORT_CJK_TERMS_METADATA_KEY: "1",
    }
    connection.executemany(
        "INSERT INTO metadata(key, value) VALUES (?, ?)",
        rows.items(),
    )


def maybe_print_progress(stats: BuildStats, progress_every: int) -> None:
    """Print build progress at the configured article interval."""
    if progress_every <= 0 or stats.articles_seen % progress_every != 0:
        return
    print(
        f"articles={stats.articles_seen} pages={stats.pages_seen} "
        f"inserted={stats.inserted_sentences} rejected={stats.rejected_sentences}"
    )


def print_summary(index_path: Path, stats: BuildStats, elapsed: float) -> None:
    """Print a final build summary."""
    print(f"\nIndex: {index_path}")
    print(f"Pages scanned: {stats.pages_seen}")
    print(f"Articles indexed: {stats.articles_seen}")
    print(f"Redirects skipped: {stats.redirects_skipped}")
    print(f"Disambiguation skipped: {stats.disambiguation_skipped}")
    print(f"Candidate sentences: {stats.candidate_sentences}")
    print(f"Rejected sentences: {stats.rejected_sentences}")
    print(f"Inserted sentences: {stats.inserted_sentences}")
    print(f"Elapsed seconds: {elapsed:.1f}")


if __name__ == "__main__":
    raise SystemExit(main())
