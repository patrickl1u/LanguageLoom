from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
)
from anki_builder_app.content.corpora.models import Example
from anki_builder_app.content.corpora.scoring import score_chinese_only_example, score_example


class ChineseOnlyScorerTests(unittest.TestCase):
    """Verify corpus examples are scored from Chinese sentence quality."""

    def test_parallel_scorer_accepts_missing_english_as_metadata_gap(self) -> None:
        example = Example(
            zh="\u8cbb\u5b5d\u901a\u672c\u4eba\u8a8d\u70ba\u9019\u662f\u4e00\u7a2e\u52d9\u5be6\u614b\u5ea6\u3002",
            en="",
            source="zhwiki",
        )

        result = score_example(example, "\u52d9\u5be6")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.en, "")
        self.assertIn("single target occurrence", result.reasons)

    def test_parallel_scorer_does_not_rank_by_english_translation_length(self) -> None:
        zh = "\u8cbb\u5b5d\u901a\u672c\u4eba\u8a8d\u70ba\u9019\u662f\u4e00\u7a2e\u52d9\u5be6\u614b\u5ea6\u3002"
        short = score_example(Example(zh=zh, en="Pragmatic.", source="test"), "\u52d9\u5be6")
        long = score_example(
            Example(
                zh=zh,
                en=(
                    "This intentionally long English translation should not make the Chinese "
                    "candidate better or worse for the retrieval pool."
                ),
                source="test",
            ),
            "\u52d9\u5be6",
        )

        self.assertIsNotNone(short)
        self.assertIsNotNone(long)
        assert short is not None and long is not None
        self.assertEqual(short.score, long.score)

    def test_chinese_only_scorer_accepts_missing_english(self) -> None:
        example = Example(
            zh="\u8cbb\u5b5d\u901a\u672c\u4eba\u8a8d\u70ba\u9019\u662f\u4e00\u7a2e\u52d9\u5be6\u614b\u5ea6\u3002",
            en="",
            source="zhwiki",
        )

        result = score_chinese_only_example(example, "\u52d9\u5be6")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.en, "")
        self.assertGreater(result.score, 0)
        self.assertIn("single target occurrence", result.reasons)

    def test_chinese_only_scorer_rejects_markup_artifacts(self) -> None:
        example = Example(
            zh="\u9019\u662f[[\u52d9\u5be6]]\u7684\u7dad\u57fa\u689d\u76ee\u4f8b\u53e5\u3002",
            en="",
            source="zhwiki",
        )

        self.assertIsNone(score_chinese_only_example(example, "\u52d9\u5be6"))

    def test_chinese_only_indexed_searcher_accepts_blank_english(self) -> None:
        with TemporaryDirectory() as temp_dir:
            index_path = Path(temp_dir) / "zhwiki_index.sqlite3"
            _write_test_index(index_path)

            settings = CorpusSearchSettings(
                candidate_limit=100_000,
                query_timeout_seconds=0.0,
                parallelism=1,
                debug=False,
            )
            aligned_results = IndexedCorpusSearcher(index_path, settings).search("\u52d9\u5be6")
            chinese_only_results = ChineseOnlyIndexedCorpusSearcher(index_path, settings).search("\u52d9\u5be6")

        self.assertEqual(len(aligned_results), 1)
        self.assertEqual(aligned_results[0].en, "")
        self.assertEqual(len(chinese_only_results), 1)
        self.assertEqual(chinese_only_results[0].en, "")

def _write_test_index(index_path: Path) -> None:
    import sqlite3

    connection = sqlite3.connect(index_path)
    try:
        connection.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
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
        connection.execute(
            "INSERT INTO metadata(key, value) VALUES ('fts_trigram', '0')"
        )
        connection.execute(
            """
            INSERT INTO examples(corpus_key, corpus_name, line_no, zh, en)
            VALUES ('zhwiki', 'zhwiki', 1, ?, '')
            """,
            ("\u8cbb\u5b5d\u901a\u8a8d\u70ba\u9019\u662f\u4e00\u7a2e\u52d9\u5be6\u614b\u5ea6\u3002",),
        )
        connection.commit()
    finally:
        connection.close()


if __name__ == "__main__":
    unittest.main()
