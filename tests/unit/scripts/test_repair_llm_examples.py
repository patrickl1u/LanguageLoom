"""Tests for explicit corpus configuration in the LLM example repair script."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    IndexedCorpusSearcher,
)
from scripts.repair_llm_examples import _replacement_candidate_config


class RepairLlmExamplesTests(unittest.TestCase):
    def test_replacement_candidate_config_uses_application_paths_and_settings(self) -> None:
        app_config = load_app_config(
            values={
                "ANKI_BUILDER_DATA_DIR": "configured-data",
                "CORPUS_SEARCH_CANDIDATE_LIMIT": "73",
                "CORPUS_SEARCH_QUERY_TIMEOUT_SECONDS": "4.5",
                "CORPUS_SEARCH_PARALLELISM": "2",
                "CORPUS_SEARCH_DEBUG": "true",
            }
        )

        http_client = Mock()
        config = _replacement_candidate_config(
            app_config,
            http_client,
            sense_model="configured-override",
        )

        self.assertEqual(
            config.sources,
            (
                (Path("configured-data/corpora/general_index.sqlite3"), IndexedCorpusSearcher),
                (Path("configured-data/corpora/literary_index.sqlite3"), IndexedCorpusSearcher),
                (
                    Path("configured-data/corpora/zhwiki_index.sqlite3"),
                    ChineseOnlyIndexedCorpusSearcher,
                ),
            ),
        )
        self.assertEqual(config.search_settings.candidate_limit, 73)
        self.assertEqual(config.search_settings.query_timeout_seconds, 4.5)
        self.assertEqual(config.search_settings.parallelism, 2)
        self.assertTrue(config.search_settings.debug)
        self.assertEqual(config.language_pack.pack_id, "chinese")
        self.assertEqual(config.sense_matcher.settings.model, "configured-override")
        self.assertIs(config.sense_matcher.client.http_client, http_client)
        self.assertIs(config.tatoeba_source._http_client, http_client)
        self.assertIs(config.language_pack.kaikki_source._http_client, http_client)
        self.assertEqual(
            config.tatoeba_source.settings.result_cache_path,
            app_config.tatoeba.result_cache_path,
        )
        self.assertEqual(
            config.tatoeba_source.settings.sentence_cache_path,
            app_config.tatoeba.sentence_cache_path,
        )


if __name__ == "__main__":
    unittest.main()
