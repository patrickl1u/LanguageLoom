"""Tests for explicit diagnostic card-builder configuration."""

from __future__ import annotations

from pathlib import Path
import unittest
from unittest.mock import Mock

from anki_builder_app.configuration.runtime import SenseFallbackProviderConfig
from scripts.diagnostics.diagnose_word_candidate import (
    _diagnostic_cache_scope,
    _diagnostic_sense_fallback_provider,
)


class DiagnoseWordCandidateTests(unittest.TestCase):
    def test_sense_fallback_provider_uses_loaded_application_config(self) -> None:
        provider_config = SenseFallbackProviderConfig(
            enabled=True,
            model="fallback-model",
            base_url="http://ollama.test:11434",
            timeout_seconds=17,
            temperature=0.2,
            top_p=0.8,
            top_k=31,
            seed=41,
            num_ctx=4096,
            num_predict=512,
            thinking=True,
            definition_model="definition-model",
            example_generation_model="generation-model",
            example_judge_model="judge-model",
            definition_thinking=False,
            example_generation_thinking=True,
            example_judge_thinking=False,
        )
        cache_path = Path("runtime/profiles/profile/cache/sense_fallback_cache.json")
        http_client = Mock()

        provider = _diagnostic_sense_fallback_provider(
            config=provider_config,
            cache_path=cache_path,
            profile_id="profile",
            language_pack_id="chinese",
            card_template_id="chinese-vocab",
            http_client=http_client,
        )

        self.assertEqual(provider.config.enabled, provider_config.enabled)
        self.assertEqual(provider.config.model, provider_config.model)
        self.assertIsNotNone(provider.provider)
        self.assertEqual(provider.provider.client.base_url, provider_config.base_url)
        self.assertIs(provider.provider.client.http_client, http_client)
        self.assertEqual(provider.config.timeout_seconds, provider_config.timeout_seconds)
        self.assertEqual(provider.config.temperature, provider_config.temperature)
        self.assertEqual(provider.config.top_p, provider_config.top_p)
        self.assertEqual(provider.config.top_k, provider_config.top_k)
        self.assertEqual(provider.config.seed, provider_config.seed)
        self.assertEqual(provider.config.num_ctx, provider_config.num_ctx)
        self.assertEqual(provider.config.num_predict, provider_config.num_predict)
        self.assertEqual(provider.config.thinking, provider_config.thinking)
        self.assertEqual(provider.config.definition_model, provider_config.definition_model)
        self.assertEqual(
            provider.config.example_generation_model,
            provider_config.example_generation_model,
        )
        self.assertEqual(provider.config.example_judge_model, provider_config.example_judge_model)
        self.assertEqual(provider.config.definition_thinking, provider_config.definition_thinking)
        self.assertEqual(
            provider.config.example_generation_thinking,
            provider_config.example_generation_thinking,
        )
        self.assertEqual(
            provider.config.example_judge_thinking,
            provider_config.example_judge_thinking,
        )
        self.assertEqual(provider.config.cache_path, cache_path)
        self.assertEqual(provider.config.profile_id, "profile")
        self.assertEqual(provider.config.language_pack_id, "chinese")
        self.assertEqual(provider.config.card_template_id, "chinese-vocab")

    def test_cache_scope_uses_explicit_profile_identity(self) -> None:
        self.assertEqual(
            _diagnostic_cache_scope("profile", "chinese", "chinese-vocab"),
            "profile:profile||language:chinese||template:chinese-vocab",
        )


if __name__ == "__main__":
    unittest.main()
