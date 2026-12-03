"""Tests for card-template and language-pack registry composition."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.composition.registry_provider import RegistryProvider
from anki_builder_app.deck_content.templates import (
    CardTemplate,
    ChineseVocabTemplate,
    EditStateFieldMap,
    JapaneseVocabTemplate,
)
from anki_builder_app.languages.ja.sources.jmdict import (
    JapaneseJmDictSource,
)
from anki_builder_app.languages.ja.translation import (
    JmDictJapaneseTextEvidence,
)


class RegistryProviderTests(unittest.TestCase):
    """Verify registry contributions are explicit provider inputs."""

    def test_japanese_text_evidence_uses_shared_jmdict_source(self) -> None:
        provider = RegistryProvider()
        source = Mock(spec=JapaneseJmDictSource)

        evidence = provider.japanese_text_evidence(source)

        self.assertIsInstance(evidence, JmDictJapaneseTextEvidence)
        self.assertIs(evidence.source, source)

    def test_card_template_registry_includes_explicit_contributions(self) -> None:
        extra_template = CardTemplate(
            template_id="extra-template",
            required_fields=("Key", "Front"),
            note_key_field="Key",
            lookup_fields=("Front",),
            edit_state_fields=EditStateFieldMap(
                primary="Front",
                secondary="Front",
                part_of_speech="Front",
                pronunciation="Front",
            ),
        )
        provider = RegistryProvider(extra_card_templates=(extra_template,))
        chinese = provider.chinese_vocab_template()
        japanese = provider.japanese_vocab_template()

        registry = provider.card_template_registry(chinese, japanese)

        self.assertIsInstance(registry.get("chinese-vocab-v1"), ChineseVocabTemplate)
        self.assertIsInstance(registry.get("japanese-vocab-v1"), JapaneseVocabTemplate)
        self.assertIs(registry.get("extra-template"), extra_template)


if __name__ == "__main__":
    unittest.main()
