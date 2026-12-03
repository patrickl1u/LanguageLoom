"""Tests for language support registry behavior."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.languages.registry import LanguageRegistry, create_default_language_registry


class LanguageRegistryTests(unittest.TestCase):
    def test_register_replaces_language_by_id_and_lists_sorted_ids(self) -> None:
        registry = LanguageRegistry()
        first = Mock()
        replacement = Mock()
        english = Mock()

        registry.register("zh", first)
        registry.register("en", english)
        registry.register("zh", replacement)

        self.assertIs(registry.get("zh"), replacement)
        self.assertEqual(registry.ids(), ("en", "zh"))

    def test_get_unknown_language_names_registered_ids(self) -> None:
        registry = LanguageRegistry()
        registry.register("zh", Mock())

        with self.assertRaisesRegex(KeyError, "registered: zh"):
            registry.get("ja")

    def test_register_rejects_empty_language_id(self) -> None:
        with self.assertRaisesRegex(ValueError, "cannot be empty"):
            LanguageRegistry().register(" ", Mock())

    def test_default_registry_includes_language_audio_adapters(self) -> None:
        registry = create_default_language_registry(Mock(), Mock())

        self.assertEqual(registry.ids(), ("ja", "zh"))


if __name__ == "__main__":
    unittest.main()
