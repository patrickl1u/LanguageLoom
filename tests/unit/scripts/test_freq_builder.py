"""Tests for the word-frequency database builder."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.freq_builder import build_chunks, get_max_id


class FrequencyBuilderTests(unittest.TestCase):
    def test_get_max_id_and_chunks_handle_sparse_and_empty_databases(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "corpus.sqlite3"
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE examples (id INTEGER PRIMARY KEY, zh TEXT)")
                connection.executemany(
                    "INSERT INTO examples (id, zh) VALUES (?, ?)",
                    [(2, "one"), (9, "two")],
                )

            self.assertEqual(get_max_id(path), 9)
            chunks = build_chunks(path, 9, 4)
            self.assertEqual(chunks[0][1], 0)
            self.assertEqual(chunks[-1][2], 9)
            self.assertTrue(all(start < end for _path, start, end in chunks))
            self.assertEqual(build_chunks(path, 0, 4), [])


if __name__ == "__main__":
    unittest.main()
