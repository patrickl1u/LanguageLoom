"""Immutable corpus release file and schema contract."""

from __future__ import annotations


MANIFEST_FORMAT_VERSION = 1
MANIFEST_FILENAME = "corpus-release.json"
INDEX_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "examples": ("id", "corpus_key", "corpus_name", "line_no", "zh", "en"),
    "metadata": ("key", "value"),
}
FREQUENCY_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "word_frequency": ("term", "count"),
}
ACTIVE_CORPUS_FILES: dict[str, dict[str, tuple[str, ...]]] = {
    "general_index.sqlite3": INDEX_REQUIRED_COLUMNS,
    "literary_index.sqlite3": INDEX_REQUIRED_COLUMNS,
    "mnbvc_index.sqlite3": INDEX_REQUIRED_COLUMNS,
    "wmt_index.sqlite3": INDEX_REQUIRED_COLUMNS,
    "word_frequency.sqlite3": FREQUENCY_REQUIRED_COLUMNS,
    "zhwiki_index.sqlite3": INDEX_REQUIRED_COLUMNS,
}


__all__ = [
    "ACTIVE_CORPUS_FILES",
    "FREQUENCY_REQUIRED_COLUMNS",
    "INDEX_REQUIRED_COLUMNS",
    "MANIFEST_FILENAME",
    "MANIFEST_FORMAT_VERSION",
]
