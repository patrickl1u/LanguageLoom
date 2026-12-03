"""Tests for the WMT News Crawl index builder."""

from __future__ import annotations

import gzip
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.content.corpora.index import ChineseOnlyIndexedCorpusSearcher, CorpusSearchSettings
from scripts import build_wmt_index


class BuildWmtIndexTests(unittest.TestCase):
    def test_discover_wmt_files_filters_and_sorts_years(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_gzip(root / "news.2023.zh.shuffled.deduped.gz", ["2023"])
            _write_gzip(root / "news.2021.zh.shuffled.deduped.gz", ["2021"])
            _write_gzip(root / "ignore.gz", ["ignored"])

            files = build_wmt_index.discover_wmt_files(root, latest_years=1)

        self.assertEqual([(item.year, item.path.name) for item in files], [(2023, "news.2023.zh.shuffled.deduped.gz")])

    def test_build_wmt_index_writes_searchable_chinese_only_index(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _write_gzip(
                root / "news.2024.zh.shuffled.deduped.gz",
                [
                    "\u4ed6\u5011\u6b63\u5728\u6539\u5584\u516c\u5171\u670d\u52d9\u54c1\u8cea\u3002",
                    "https://example.invalid/\u4e0d\u61c9\u6536\u9304",
                    "\u77ed",
                ],
            )
            _write_gzip(
                root / "news.2025.zh.shuffled.deduped.gz",
                ["\u9019\u9805\u63aa\u65bd\u6539\u5584\u4e86\u7576\u5730\u4ea4\u901a\u3002"],
            )
            files = build_wmt_index.discover_wmt_files(root)
            index_path = root / "wmt_index.sqlite3"

            stats = build_wmt_index.build_wmt_index(
                files,
                index_path=index_path,
                replace=True,
                batch_size=1,
                progress_every=0,
            )

            metadata = _metadata(index_path)
            corpus_rows = _corpus_rows(index_path)
            searcher = ChineseOnlyIndexedCorpusSearcher(
                index_path,
                CorpusSearchSettings(
                    candidate_limit=100_000,
                    query_timeout_seconds=0.0,
                    parallelism=1,
                    debug=False,
                ),
            )
            results = searcher.search("\u6539\u5584", limit=5)

        self.assertEqual(stats.files_seen, 2)
        self.assertEqual(stats.lines_seen, 4)
        self.assertEqual(stats.rejected_lines, 2)
        self.assertEqual(stats.inserted_sentences, 2)
        self.assertEqual(metadata["corpus_family"], "wmt_news")
        self.assertEqual(metadata["schema_version"], "2")
        self.assertEqual(metadata["years"], "2024,2025")
        self.assertEqual(metadata["chinese_only"], "1")
        self.assertEqual(metadata["short_cjk_terms"], "1")
        self.assertEqual(metadata["inserted_sentences"], "2")
        self.assertEqual(corpus_rows, [("wmt_news_2024", "WMT News Crawl 2024", 1), ("wmt_news_2025", "WMT News Crawl 2025", 1)])
        self.assertEqual(len(results), 2)
        self.assertTrue(all(result.example.source == "WMT" for result in results))


def _write_gzip(path: Path, lines: list[str]) -> None:
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for line in lines:
            handle.write(line + "\n")


def _metadata(index_path: Path) -> dict[str, str]:
    connection = sqlite3.connect(index_path)
    try:
        return dict(connection.execute("SELECT key, value FROM metadata").fetchall())
    finally:
        connection.close()


def _corpus_rows(index_path: Path) -> list[tuple[str, str, int]]:
    connection = sqlite3.connect(index_path)
    try:
        return [
            (str(row[0]), str(row[1]), int(row[2]))
            for row in connection.execute(
                """
                SELECT corpus_key, corpus_name, COUNT(*)
                FROM examples
                GROUP BY corpus_key, corpus_name
                ORDER BY corpus_key
                """
            )
        ]
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
