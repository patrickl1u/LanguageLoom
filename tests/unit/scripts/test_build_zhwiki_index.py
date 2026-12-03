"""Tests for the zhwiki SQLite index builder."""

from __future__ import annotations

import bz2
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.content.corpora.index import ChineseOnlyIndexedCorpusSearcher, CorpusSearchSettings
from scripts import build_zhwiki_index


class BuildZhwikiIndexTests(unittest.TestCase):
    def test_build_zhwiki_index_writes_short_cjk_term_index(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            dump_path = root / "zhwiki.xml.bz2"
            _write_bz2(
                dump_path,
                """
                <mediawiki>
                  <page>
                    <title>喝茶</title>
                    <ns>0</ns>
                    <revision>
                      <text>不常喝茶的人清晨空腹喝茶更容易不適。</text>
                    </revision>
                  </page>
                </mediawiki>
                """,
            )
            index_path = root / "zhwiki_index.sqlite3"

            stats = build_zhwiki_index.build_zhwiki_index(
                dump_path,
                index_path=index_path,
                max_pages=None,
                max_articles=None,
                batch_size=1,
                progress_every=0,
                replace=True,
            )

            metadata = _metadata(index_path)
            searcher = ChineseOnlyIndexedCorpusSearcher(
                index_path,
                CorpusSearchSettings(
                    candidate_limit=100_000,
                    query_timeout_seconds=0.0,
                    parallelism=1,
                    debug=False,
                ),
            )
            results = searcher.search("\u7a7a\u8179", limit=5)

        self.assertEqual(stats.pages_seen, 1)
        self.assertEqual(stats.inserted_sentences, 1)
        self.assertEqual(metadata["schema_version"], "2")
        self.assertEqual(metadata["short_cjk_terms"], "1")
        self.assertEqual(len(results), 1)
        self.assertIn("\u7a7a\u8179", results[0].zh)


def _write_bz2(path: Path, text: str) -> None:
    with bz2.open(path, "wt", encoding="utf-8") as handle:
        handle.write(text)


def _metadata(index_path: Path) -> dict[str, str]:
    connection = sqlite3.connect(index_path)
    try:
        return dict(connection.execute("SELECT key, value FROM metadata").fetchall())
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
