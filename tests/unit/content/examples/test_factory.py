"""Tests for configured example-source factories."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from anki_builder_app.content.examples.factory import (
    create_configured_sense_matcher,
    create_configured_tatoeba_source,
)


class ExampleSourceFactoryTests(unittest.TestCase):
    def test_sense_matcher_factory_requires_config_and_applies_model_override(self) -> None:
        config = SimpleNamespace(model="default", base_url="http://ollama", timeout_seconds=9)
        http_client = Mock()

        matcher = create_configured_sense_matcher(config, http_client, model=" override ")

        self.assertEqual(matcher.settings.model, "override")
        self.assertEqual(matcher.settings.timeout_seconds, 9)
        self.assertEqual(matcher.client.base_url, "http://ollama")
        self.assertIs(matcher.client.http_client, http_client)

    def test_factory_maps_every_tatoeba_runtime_setting(self) -> None:
        config = SimpleNamespace(
            result_cache_path=Path("result.json"),
            sentence_cache_path=Path("sentences.json"),
            api_url="https://example.invalid",
            request_delay_seconds=0.25,
            request_timeout_seconds=8.0,
            max_sentences=12,
            max_tag_attempts=4,
            hanlp_model="MODEL",
        )

        http_client = Mock()
        source = create_configured_tatoeba_source(config, http_client)

        self.assertEqual(source.settings.result_cache_path, Path("result.json"))
        self.assertEqual(source.settings.sentence_cache_path, Path("sentences.json"))
        self.assertEqual(source.settings.api_url, "https://example.invalid")
        self.assertEqual(source.settings.request_delay_seconds, 0.25)
        self.assertEqual(source.settings.request_timeout_seconds, 8.0)
        self.assertEqual(source.settings.max_sentences, 12)
        self.assertEqual(source.settings.max_tag_attempts, 4)
        self.assertEqual(source.settings.hanlp_model, "MODEL")
        self.assertIs(source._http_client, http_client)


if __name__ == "__main__":
    unittest.main()
