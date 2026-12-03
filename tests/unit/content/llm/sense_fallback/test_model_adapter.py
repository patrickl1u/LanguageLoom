"""Tests for sense-fallback model option resolution."""

from __future__ import annotations

from pathlib import Path
import unittest

from anki_builder_app.content.llm.sense_fallback.model_adapter import (
    ollama_options,
    operation_model,
    thinking_prefix,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    SenseFallbackConfig,
)


class SenseFallbackModelAdapterTests(unittest.TestCase):
    def test_resolves_operation_overrides_without_mutating_base_config(
        self,
    ) -> None:
        config = SenseFallbackConfig(
            enabled=True,
            model="qwen3:14b",
            timeout_seconds=90,
            cache_path=Path("cache.json"),
            cache_version="v1",
            profile_id="profile",
            language_pack_id="chinese",
            card_template_id="chinese-vocab-v1",
            definition_model="definition-model",
        )

        self.assertEqual(
            operation_model(config, "definition"),
            "definition-model",
        )
        self.assertEqual(
            operation_model(config, "example_generation"),
            "qwen3:14b",
        )
        self.assertEqual(
            thinking_prefix(config, "example_generation"),
            "/no_think\n",
        )
        self.assertEqual(ollama_options(config)["seed"], config.seed)

    def test_non_qwen_model_does_not_receive_qwen_thinking_control(self) -> None:
        config = SenseFallbackConfig(
            enabled=True,
            model="llama3.2:latest",
            timeout_seconds=90,
            cache_path=Path("cache.json"),
            cache_version="v1",
            profile_id="profile",
            language_pack_id="chinese",
            card_template_id="chinese-vocab-v1",
        )

        self.assertEqual(thinking_prefix(config, "definition"), "")


if __name__ == "__main__":
    unittest.main()
