"""Query word frequencies from the generated corpus database."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from scripts import WORKSPACE_ROOT


DEFAULT_DB_PATH = WORKSPACE_ROOT / "data" / "corpora" / "word_frequency.sqlite3"


def query_frequencies(db_path: Path, words: list[str]) -> dict[str, int]:
    """Return frequency counts for the requested words."""
    if not words:
        return {}
    placeholders = ",".join("?" for _word in words)
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as connection:
        rows = connection.execute(
            f"SELECT term, count FROM word_frequency WHERE term IN ({placeholders})",
            words,
        ).fetchall()
    return {str(term): int(count) for term, count in rows}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("words", nargs="+", help="Terms to query.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    frequencies = query_frequencies(args.db, args.words)
    for word in args.words:
        print(f"{word}\t{frequencies.get(word, 0)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
