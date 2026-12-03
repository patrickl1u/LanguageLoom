"""Tests for sense-fallback cache ownership and codecs."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from anki_builder_app.content.llm.sense_fallback.cache import (
    SenseFallbackCacheRegistry,
    definition_from_cache,
    normalize_sense_fallback_cache,
)


class SenseFallbackCacheTests(unittest.TestCase):
    def test_registry_reuses_canonical_path_and_normalizes_payloads(self) -> None:
        with TemporaryDirectory() as temp_dir:
            registry = SenseFallbackCacheRegistry()
            path = Path(temp_dir) / "sense-cache.json"

            self.assertIs(
                registry.repository(path),
                registry.repository(path.parent / "." / path.name),
            )
            self.assertEqual(
                normalize_sense_fallback_cache(
                    {"valid": {"definition": "water"}, "invalid": []}
                ),
                {"valid": {"definition": "water"}},
            )
            result = definition_from_cache(
                {"definition": " water ", "confidence": 2},
                cache_key="key",
            )
            self.assertTrue(result.cached)
            self.assertEqual(result.definition, "water")
            self.assertEqual(result.confidence, 1.0)


if __name__ == "__main__":
    unittest.main()
