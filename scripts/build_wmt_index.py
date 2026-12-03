"""Build a SQLite corpus index from cached WMT Chinese News Crawl files."""

from __future__ import annotations

import argparse
import gzip
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Iterable

from scripts import WORKSPACE_ROOT

from anki_builder_app.content.corpora.index import (
    SHORT_CJK_TERMS_METADATA_KEY,
    create_fts_table,
    create_short_cjk_terms_table,
    insert_fts_rows,
    insert_rows,
    insert_short_cjk_terms_for_rows,
)


DEFAULT_INPUT_DIR = Path(os.getenv("WMT_NEWS_CACHE_DIR", WORKSPACE_ROOT / "runtime" / "cache" / "wmt_news_zh"))
DEFAULT_INDEX_PATH = WORKSPACE_ROOT / "data" / "corpora" / "wmt_index.sqlite3"
SCHEMA_VERSION = "2"
CORPUS_FAMILY = "wmt_news"
WMT_FILENAME_RE = re.compile(r"^news\.(?P<year>\d{4})\.zh\.shuffled\.deduped\.gz$")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
HTML_TAG_RE = re.compile(r"<[^>]+>")
URL_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class WmtNewsFile:
    """One cached WMT News Crawl file selected for indexing."""

    year: int
    path: Path

    @property
    def corpus_key(self) -> str:
        return f"wmt_news_{self.year}"

    @property
    def corpus_name(self) -> str:
        return f"WMT News Crawl {self.year}"


@dataclass
class YearStats:
    """Counters for one WMT year."""

    lines_seen: int = 0
    rejected_lines: int = 0
    inserted_sentences: int = 0


@dataclass
class BuildStats:
    """Counters collected while building a WMT index."""

    files_seen: int = 0
    lines_seen: int = 0
    rejected_lines: int = 0
    inserted_sentences: int = 0
    years: dict[int, YearStats] = field(default_factory=dict)


def main() -> int:
    """Build the WMT SQLite index and print progress."""

    args = parse_args()
    input_dir = Path(args.input_dir)
    index_path = Path(args.index)
    if not input_dir.exists():
        print(f"WMT input directory not found: {input_dir}")
        return 1
    if index_path.exists() and not args.replace:
        print(f"Index already exists: {index_path}")
        print("Pass --replace to rebuild it.")
        return 1

    files = discover_wmt_files(
        input_dir,
        years=tuple(args.year),
        latest_years=args.latest_years or None,
    )
    if not files:
        print(f"No WMT News Crawl files found in {input_dir}")
        return 1

    started = perf_counter()
    stats = build_wmt_index(
        files,
        index_path=index_path,
        replace=args.replace,
        batch_size=args.batch_size,
        max_lines_per_year=args.max_lines_per_year or None,
        max_sentences=args.max_sentences or None,
        min_cjk_chars=args.min_cjk_chars,
        max_chars=args.max_chars,
        progress_every=args.progress_every,
    )
    print_summary(index_path, files, stats, perf_counter() - started)
    return 0


def parse_args() -> argparse.Namespace:
    """Return command-line arguments for the WMT index builder."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", default=str(DEFAULT_INPUT_DIR), help="Directory with news.<year>.zh.shuffled.deduped.gz files.")
    parser.add_argument("--index", default=str(DEFAULT_INDEX_PATH), help="SQLite index path to write.")
    parser.add_argument("--replace", action="store_true", help="Replace an existing index.")
    parser.add_argument("--year", action="append", type=int, default=[], help="WMT year to include. Repeatable.")
    parser.add_argument("--latest-years", type=int, default=0, help="Use the latest N discovered years. 0 means all selected years.")
    parser.add_argument("--max-lines-per-year", type=int, default=0, help="Smoke-test line cap per year. 0 means no cap.")
    parser.add_argument("--max-sentences", type=int, default=0, help="Stop after inserting this many accepted sentences. 0 means no cap.")
    parser.add_argument("--min-cjk-chars", type=int, default=4, help="Reject lines with fewer CJK characters.")
    parser.add_argument("--max-chars", type=int, default=180, help="Reject lines longer than this many characters. 0 disables.")
    parser.add_argument("--batch-size", type=int, default=10_000, help="SQLite insert batch size.")
    parser.add_argument("--progress-every", type=int, default=250_000, help="Print progress every N scanned lines. 0 disables.")
    args = parser.parse_args()
    if args.latest_years < 0:
        parser.error("--latest-years must be >= 0")
    if args.max_lines_per_year < 0:
        parser.error("--max-lines-per-year must be >= 0")
    if args.max_sentences < 0:
        parser.error("--max-sentences must be >= 0")
    if args.min_cjk_chars < 1:
        parser.error("--min-cjk-chars must be >= 1")
    if args.max_chars < 0:
        parser.error("--max-chars must be >= 0")
    if args.batch_size < 1:
        parser.error("--batch-size must be >= 1")
    if args.progress_every < 0:
        parser.error("--progress-every must be >= 0")
    return args


def discover_wmt_files(
    input_dir: Path,
    *,
    years: tuple[int, ...] = (),
    latest_years: int | None = None,
) -> tuple[WmtNewsFile, ...]:
    """Return matching WMT News Crawl files sorted by year."""

    wanted_years = set(years)
    files: list[WmtNewsFile] = []
    for path in input_dir.iterdir() if input_dir.exists() else ():
        match = WMT_FILENAME_RE.match(path.name)
        if not match:
            continue
        year = int(match.group("year"))
        if wanted_years and year not in wanted_years:
            continue
        files.append(WmtNewsFile(year=year, path=path))
    files.sort(key=lambda item: item.year)
    if latest_years:
        files = files[-latest_years:]
    return tuple(files)


def build_wmt_index(
    files: Iterable[WmtNewsFile],
    *,
    index_path: Path,
    replace: bool,
    batch_size: int = 10_000,
    max_lines_per_year: int | None = None,
    max_sentences: int | None = None,
    min_cjk_chars: int = 4,
    max_chars: int = 180,
    progress_every: int = 250_000,
) -> BuildStats:
    """Create a WMT News Crawl sentence index using blank English fields."""

    selected_files = tuple(files)
    if not selected_files:
        raise ValueError("build_wmt_index requires at least one WMT file")
    index_path.parent.mkdir(parents=True, exist_ok=True)
    if index_path.exists() and not replace:
        raise FileExistsError(index_path)

    temp_path = index_path.with_name(f"{index_path.name}.tmp")
    if temp_path.exists():
        temp_path.unlink()

    stats = BuildStats(files_seen=len(selected_files))
    connection = sqlite3.connect(temp_path)
    try:
        initialise_schema(connection)
        fts_available = create_fts_table(connection)
        rows: list[tuple[str, str, int, str, str]] = []
        fts_rows: list[tuple[int, str]] = []

        for source_file in selected_files:
            year_stats = stats.years.setdefault(source_file.year, YearStats())
            add_file_rows(
                source_file,
                stats,
                year_stats,
                rows,
                connection=connection,
                fts_rows=fts_rows,
                fts_available=fts_available,
                batch_size=batch_size,
                max_lines_per_year=max_lines_per_year,
                max_sentences=max_sentences,
                min_cjk_chars=min_cjk_chars,
                max_chars=max_chars,
                progress_every=progress_every,
            )
            if max_sentences is not None and stats.inserted_sentences >= max_sentences:
                break

        if rows:
            flush_rows(connection, rows, fts_rows, fts_available)
        write_metadata(connection, selected_files, stats, fts_available)
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        connection.close()
        remove_sqlite_files(temp_path)
        raise
    else:
        connection.close()

    remove_sqlite_sidecars(index_path)
    if index_path.exists():
        index_path.unlink()
    temp_path.replace(index_path)
    remove_sqlite_sidecars(temp_path)
    return stats


def initialise_schema(connection: sqlite3.Connection) -> None:
    """Create the corpus index schema."""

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


def add_file_rows(
    source_file: WmtNewsFile,
    stats: BuildStats,
    year_stats: YearStats,
    rows: list[tuple[str, str, int, str, str]],
    *,
    connection: sqlite3.Connection,
    fts_rows: list[tuple[int, str]],
    fts_available: bool,
    batch_size: int,
    max_lines_per_year: int | None,
    max_sentences: int | None,
    min_cjk_chars: int,
    max_chars: int,
    progress_every: int,
) -> None:
    """Append clean WMT sentence rows from one gzip file."""

    with gzip.open(source_file.path, "rt", encoding="utf-8", errors="replace") as handle:
        for raw_line_no, raw_line in enumerate(handle, start=1):
            if max_lines_per_year is not None and raw_line_no > max_lines_per_year:
                break
            stats.lines_seen += 1
            year_stats.lines_seen += 1
            sentence = clean_wmt_line(raw_line)
            if reject_wmt_sentence(sentence, min_cjk_chars=min_cjk_chars, max_chars=max_chars):
                stats.rejected_lines += 1
                year_stats.rejected_lines += 1
                maybe_print_progress(stats, progress_every)
                continue
            rows.append((source_file.corpus_key, source_file.corpus_name, raw_line_no, sentence, ""))
            stats.inserted_sentences += 1
            year_stats.inserted_sentences += 1
            if len(rows) >= batch_size:
                flush_rows(connection, rows, fts_rows, fts_available)
            maybe_print_progress(stats, progress_every)
            if max_sentences is not None and stats.inserted_sentences >= max_sentences:
                break


def clean_wmt_line(raw_line: str) -> str:
    """Return a normalized WMT sentence line."""

    value = raw_line.replace("\ufeff", "").strip()
    value = HTML_TAG_RE.sub("", value)
    value = SPACE_RE.sub(" ", value)
    return value.strip()


def reject_wmt_sentence(sentence: str, *, min_cjk_chars: int, max_chars: int) -> bool:
    """Return whether a WMT line is unsuitable for the corpus index."""

    if not sentence:
        return True
    if max_chars and len(sentence) > max_chars:
        return True
    if URL_RE.search(sentence):
        return True
    cjk_count = len(CJK_RE.findall(sentence))
    return cjk_count < min_cjk_chars


def flush_rows(
    connection: sqlite3.Connection,
    rows: list[tuple[str, str, int, str, str]],
    fts_rows: list[tuple[int, str]],
    fts_available: bool,
) -> None:
    """Insert pending examples and optional FTS rows into SQLite."""

    first_id = insert_rows(connection, rows)
    insert_short_cjk_terms_for_rows(connection, first_id, rows)
    if fts_available:
        fts_rows.extend((first_id + offset, row[3]) for offset, row in enumerate(rows))
        insert_fts_rows(connection, fts_rows)
        fts_rows.clear()
    connection.commit()
    rows.clear()


def write_metadata(
    connection: sqlite3.Connection,
    files: tuple[WmtNewsFile, ...],
    stats: BuildStats,
    fts_available: bool,
) -> None:
    """Write index metadata."""

    rows = {
        "schema_version": SCHEMA_VERSION,
        "corpus_family": CORPUS_FAMILY,
        "years": ",".join(str(item.year) for item in files),
        "chinese_only": "1",
        "fts_trigram": "1" if fts_available else "0",
        SHORT_CJK_TERMS_METADATA_KEY: "1",
        "inserted_sentences": str(stats.inserted_sentences),
        "lines_seen": str(stats.lines_seen),
    }
    connection.executemany("INSERT INTO metadata(key, value) VALUES (?, ?)", rows.items())


def remove_sqlite_files(path: Path) -> None:
    """Remove a SQLite database path and its common sidecars."""

    if path.exists():
        path.unlink()
    remove_sqlite_sidecars(path)


def remove_sqlite_sidecars(path: Path) -> None:
    """Remove SQLite sidecar files for a database path when present."""

    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def maybe_print_progress(stats: BuildStats, progress_every: int) -> None:
    """Print build progress at the configured line interval."""

    if progress_every <= 0 or stats.lines_seen % progress_every != 0:
        return
    print(
        f"lines={stats.lines_seen} inserted={stats.inserted_sentences} "
        f"rejected={stats.rejected_lines}",
        flush=True,
    )


def print_summary(
    index_path: Path,
    files: tuple[WmtNewsFile, ...],
    stats: BuildStats,
    elapsed: float,
) -> None:
    """Print a final build summary."""

    print(f"\nIndex: {index_path}")
    print("Years: " + ", ".join(str(item.year) for item in files))
    print(f"Files indexed: {stats.files_seen}")
    print(f"Lines scanned: {stats.lines_seen}")
    print(f"Rejected lines: {stats.rejected_lines}")
    print(f"Inserted sentences: {stats.inserted_sentences}")
    for year in sorted(stats.years):
        year_stats = stats.years[year]
        print(
            f"  {year}: lines={year_stats.lines_seen} "
            f"inserted={year_stats.inserted_sentences} rejected={year_stats.rejected_lines}"
        )
    print(f"Elapsed seconds: {elapsed:.1f}")


if __name__ == "__main__":
    raise SystemExit(main())
