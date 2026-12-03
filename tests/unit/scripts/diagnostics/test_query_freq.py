"""Tests for querying the word-frequency database."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.diagnostics.query_freq import query_frequencies


class FrequencyQueryTests(unittest.TestCase):
    def test_query_frequencies_returns_only_present_terms(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "frequency.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute(
                    "CREATE TABLE word_frequency (term TEXT PRIMARY KEY, count INTEGER NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO word_frequency (term, count) VALUES (?, ?)",
                    ("known", 42),
                )

            self.assertEqual(
                query_frequencies(path, ["known", "missing"]),
                {"known": 42},
            )
            self.assertEqual(query_frequencies(path, []), {})


if __name__ == "__main__":
    unittest.main()
