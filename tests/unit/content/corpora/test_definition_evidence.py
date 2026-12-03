"""Tests for indexed zhwiki definition evidence."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from anki_builder_app.content.corpora.definition_evidence import (
    IndexedZhwikiDefinitionEvidenceProvider,
)
from anki_builder_app.content.corpora.index import CorpusSearchSettings


class IndexedZhwikiDefinitionEvidenceProviderTests(unittest.TestCase):
    def test_collect_uses_explicit_settings_and_deduplicates_evidence(self) -> None:
        settings = CorpusSearchSettings(
            candidate_limit=29,
            query_timeout_seconds=1.5,
            parallelism=2,
            debug=True,
        )
        searcher = Mock()
        match = SimpleNamespace(
            zh="target sentence",
            en="translation",
            source="zhwiki",
            example=SimpleNamespace(ref="zhwiki:1"),
            score=12.5,
        )
        searcher.search.side_effect = [[match], [match]]
        index_path = Path("zhwiki.sqlite3")
        provider = IndexedZhwikiDefinitionEvidenceProvider(index_path, settings)

        with (
            patch.object(Path, "exists", return_value=True),
            patch(
                "anki_builder_app.content.corpora.definition_evidence."
                "ChineseOnlyIndexedCorpusSearcher",
                return_value=searcher,
            ) as searcher_cls,
        ):
            evidence = provider.collect(
                ("target", "variant"),
                limit=4,
                candidate_limit=29,
            )

        searcher_cls.assert_called_once_with(index_path, settings)
        self.assertEqual(
            searcher.search.call_args_list,
            [call("target", limit=4), call("variant", limit=4)],
        )
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].lookup_term, "target")

    def test_collect_requires_a_positive_limit_and_existing_index(self) -> None:
        settings = CorpusSearchSettings(10, 0.0, 1, False)
        provider = IndexedZhwikiDefinitionEvidenceProvider(
            Path("missing.sqlite3"),
            settings,
        )

        with self.assertRaisesRegex(ValueError, "at least 1"):
            provider.collect(("term",), limit=0, candidate_limit=10)
        with self.assertRaises(FileNotFoundError):
            provider.collect(("term",), limit=1, candidate_limit=10)


if __name__ == "__main__":
    unittest.main()
