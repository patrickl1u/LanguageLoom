"""Build a corpus word-frequency SQLite database from indexed examples."""

from __future__ import annotations

import argparse
import sqlite3
from collections import Counter
from multiprocessing import Pool, cpu_count
from pathlib import Path

import jieba

from scripts import WORKSPACE_ROOT


DEFAULT_DATA_DIR = WORKSPACE_ROOT / "data" / "corpora"
DEFAULT_CORPORA = (
    "general_index.sqlite3",
    "literary_index.sqlite3",
    "zhwiki_index.sqlite3",
)


def get_max_id(db_path: Path) -> int:
    """Return the highest example ID in one corpus database."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as connection:
        row = connection.execute("SELECT MAX(id) FROM examples").fetchone()
    return int(row[0] or 0)


def build_chunks(db_path: Path, max_id: int, chunk_count: int) -> list[tuple[str, int, int]]:
    """Split one corpus ID range into non-empty contiguous chunks."""
    if max_id <= 0:
        return []
    chunk_count = max(1, min(chunk_count, max_id))
    size = max(1, max_id // chunk_count)
    chunks: list[tuple[str, int, int]] = []
    start = 0
    while start < max_id:
        end = min(max_id, start + size)
        if len(chunks) == chunk_count - 1:
            end = max_id
        chunks.append((str(db_path), start, end))
        start = end
    return chunks


def count_range(args: tuple[str, int, int]) -> Counter[str]:
    """Count segmented terms in one corpus ID range."""
    db_path, start_id, end_id = args
    counts: Counter[str] = Counter()
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as connection:
        last_id = start_id
        while True:
            rows = connection.execute(
                "SELECT id, zh FROM examples WHERE id > ? AND id <= ? ORDER BY id LIMIT 5000",
                (last_id, end_id),
            ).fetchall()
            if not rows:
                break
            for _row_id, text in rows:
                if text:
                    counts.update(term for term in jieba.cut(text, HMM=False) if term.strip())
            last_id = int(rows[-1][0])
    return counts


def build_frequency_database(
    corpus_paths: list[Path],
    output_path: Path,
    *,
    workers: int,
    chunks_per_worker: int,
) -> int:
    """Count all configured corpora and replace the output frequency table."""
    missing = [str(path) for path in corpus_paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing corpus database(s): {', '.join(missing)}")

    max_ids = {path: get_max_id(path) for path in corpus_paths}
    total_rows = sum(max_ids.values())
    if total_rows <= 0:
        raise ValueError("configured corpus databases contain no examples")

    target_chunks = max(1, workers * chunks_per_worker)
    chunks: list[tuple[str, int, int]] = []
    for path, max_id in max_ids.items():
        share = max(1, round(target_chunks * (max_id / total_rows)))
        chunks.extend(build_chunks(path, max_id, share))

    total: Counter[str] = Counter()
    with Pool(processes=workers) as pool:
        for index, result in enumerate(pool.imap_unordered(count_range, chunks), 1):
            total.update(result)
            print(f"  chunk {index}/{len(chunks)} done")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(output_path) as connection:
        connection.execute("DROP TABLE IF EXISTS word_frequency")
        connection.execute(
            "CREATE TABLE word_frequency (term TEXT PRIMARY KEY, count INTEGER NOT NULL) WITHOUT ROWID"
        )
        connection.executemany(
            "INSERT INTO word_frequency (term, count) VALUES (?, ?)",
            total.items(),
        )
    return len(total)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument(
        "--corpus",
        action="append",
        type=Path,
        help="Corpus SQLite path; repeat for multiple corpora.",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workers", type=int, default=cpu_count())
    parser.add_argument("--chunks-per-worker", type=int, default=4)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    corpus_paths = args.corpus or [args.data_dir / name for name in DEFAULT_CORPORA]
    output_path = args.output or args.data_dir / "word_frequency.sqlite3"
    workers = max(1, args.workers)
    print(f"{workers} workers across {len(corpus_paths)} corpus database(s)")
    unique_terms = build_frequency_database(
        corpus_paths,
        output_path,
        workers=workers,
        chunks_per_worker=max(1, args.chunks_per_worker),
    )
    print(f"Done. {unique_terms} unique terms written to {output_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
