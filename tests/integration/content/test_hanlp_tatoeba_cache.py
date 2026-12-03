"""Integration tests for isolated Tatoeba sentence cache instances."""

from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import Mock
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.content.examples.hanlp_tatoeba import (
    TatoebaExampleSource,
    TatoebaSettings,
    sentence_cache_key,
)


class TatoebaSentenceCacheTests(unittest.TestCase):
    def test_cache_persists_across_source_instances_without_shared_globals(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            settings = TatoebaSettings(
                result_cache_path=root / "result.json",
                sentence_cache_path=root / "sentences.json",
                api_url="https://example.invalid",
                request_delay_seconds=0.0,
                request_timeout_seconds=1.0,
                max_sentences=20,
                max_tag_attempts=10,
                hanlp_model="model",
            )
            scope = "profile:test||language:chinese||template:chinese-vocab-v1"
            term = "進行"
            text = "正在進行測試。"
            first = TatoebaExampleSource(settings, Mock())
            with patch.object(
                first,
                "_tatoeba_get",
                return_value={
                    "data": [
                        {
                            "text": text,
                            "translations": [[{"lang": "eng", "text": "Testing is underway."}]],
                        }
                    ]
                },
            ):
                fetched = first.fetch_sentences(
                    term,
                    cache_scope=scope,
                    language_code="cmn",
                )

            second = TatoebaExampleSource(settings, Mock())
            with patch.object(second, "_tatoeba_get", side_effect=AssertionError("cache miss")):
                cached = second.fetch_sentences(
                    term,
                    cache_scope=scope,
                    language_code="cmn",
                )

            self.assertEqual(cached, fetched)
            payload = json.loads(settings.sentence_cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                payload[
                    sentence_cache_key(
                        term,
                        cache_scope=scope,
                        language_code="cmn",
                    )
                ],
                fetched,
            )


if __name__ == "__main__":
    unittest.main()
