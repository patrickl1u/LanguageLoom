"""Tests for corpus-backed practice reading contexts."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from anki_builder_app.content.corpora.index import CorpusSearchSettings
from anki_builder_app.practice.domain.models import PracticeCard
from anki_builder_app.practice.infrastructure.corpus.reading_context import (
    CorpusReadingContextProvider,
    NullReadingContextProvider,
    _dedupe_preserve_order,
    _limit_sentences_around_anchor,
    _parse_ref,
)


class CorpusReadingContextProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.index_path = Path(self.temp_dir.name) / "context.sqlite3"
        connection = sqlite3.connect(self.index_path)
        try:
            connection.execute(
                "CREATE TABLE examples (corpus_key TEXT NOT NULL, line_no INTEGER NOT NULL, zh TEXT NOT NULL)"
            )
            connection.executemany(
                "INSERT INTO examples(corpus_key, line_no, zh) VALUES (?, ?, ?)",
                [("book", line_no, f"sentence {line_no}") for line_no in range(1, 9)],
            )
            connection.execute(
                "INSERT INTO examples(corpus_key, line_no, zh) VALUES (?, ?, ?)",
                ("book", 20, "target appears here"),
            )
            connection.commit()
        finally:
            connection.close()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_context_for_card_uses_direct_match_and_nearby_rows(self) -> None:
        provider = CorpusReadingContextProvider(
            before=2,
            after=2,
            indexes=((self.index_path, FailingSearcher),),
            search_settings=_search_settings(),
        )
        card = _card(word="sentence", example="sentence 4")

        context = provider.context_for_card(card)

        self.assertEqual(context, "sentence 2\nsentence 3\nsentence 4\nsentence 5\nsentence 6")

    def test_context_for_card_returns_none_for_blank_or_single_row_context(self) -> None:
        provider = CorpusReadingContextProvider(
            before=0,
            after=0,
            indexes=((self.index_path, FailingSearcher),),
            search_settings=_search_settings(),
        )

        self.assertIsNone(provider.context_for_card(_card(example="")))
        self.assertIsNone(provider.context_for_card(_card(word="target", example="target appears here")))

    def test_contexts_for_card_deduplicates_refs_and_honors_limit(self) -> None:
        Searcher.results = [
            _result("source-a", "book:2", "sentence 2"),
            _result("source-a", "book:2", "duplicate"),
            _result("source-b", "book:5", "sentence 5"),
            _result("source-c", "invalid", "invalid"),
        ]
        provider = CorpusReadingContextProvider(
            before=1,
            after=1,
            indexes=((self.index_path, Searcher),),
            search_settings=_search_settings(),
        )

        contexts = provider.contexts_for_card(_card(), limit=2)

        self.assertEqual([row[1] for row in contexts], ["book:2", "book:5"])
        self.assertEqual(contexts[0][2], "sentence 2")
        self.assertEqual(contexts[0][3], "sentence 1\nsentence 2\nsentence 3")

    def test_missing_index_and_search_errors_return_no_contexts(self) -> None:
        missing = self.index_path.with_name("missing.sqlite3")
        missing_provider = CorpusReadingContextProvider(
            indexes=((missing, Searcher),),
            search_settings=_search_settings(),
        )
        failing_provider = CorpusReadingContextProvider(
            indexes=((self.index_path, FailingSearcher),),
            search_settings=_search_settings(),
        )

        self.assertEqual(missing_provider.contexts_for_card(_card()), [])
        self.assertEqual(failing_provider.contexts_for_card(_card()), [])

    def test_null_provider_never_returns_context(self) -> None:
        provider = NullReadingContextProvider()

        self.assertIsNone(provider.context_for_card(_card()))
        self.assertEqual(provider.contexts_for_card(_card()), [])

    def test_ref_dedupe_and_window_helpers_handle_edges(self) -> None:
        self.assertEqual(_parse_ref("book:12"), ("book", 12))
        self.assertEqual(_parse_ref("missing"), (None, None))
        self.assertEqual(_parse_ref("book:bad"), (None, None))
        self.assertEqual(
            _dedupe_preserve_order([(1, "one"), (2, "one"), (3, "three")]),
            [(1, "one"), (3, "three")],
        )
        rows = [(number, str(number)) for number in range(1, 9)]
        self.assertEqual(_limit_sentences_around_anchor(rows, 1, 5), ["1", "2", "3", "4", "5"])
        self.assertEqual(_limit_sentences_around_anchor(rows, 99, 5), ["3", "4", "5", "6", "7"])


class Searcher:
    results: list[SimpleNamespace] = []

    def __init__(self, path: Path, settings: CorpusSearchSettings) -> None:
        self.path = path
        self.settings = settings

    def search(self, term: str, *, limit: int):
        del term, limit
        return self.results


class FailingSearcher:
    def __init__(self, path: Path, settings: CorpusSearchSettings) -> None:
        self.path = path
        self.settings = settings

    def search(self, term: str, *, limit: int):
        del term, limit
        raise RuntimeError("search failed")


def _result(source: str, ref: str, zh: str) -> SimpleNamespace:
    return SimpleNamespace(source=source, zh=zh, example=SimpleNamespace(ref=ref))


def _search_settings() -> CorpusSearchSettings:
    return CorpusSearchSettings(
        candidate_limit=100_000,
        query_timeout_seconds=0.0,
        parallelism=1,
        debug=False,
    )


def _card(*, word: str = "sentence", example: str = "sentence 4") -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="1",
        traditional=word,
        simplified=word,
        pos="n",
        pinyin="",
        definition_html="definition",
        definition_text="definition",
        example_html=example,
        example_text=example,
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()
