"""Tests for Japanese dictionary-backed translation evidence."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource
from anki_builder_app.languages.ja.translation import (
    JmDictJapaneseTextEvidence,
)


class JmDictJapaneseTextEvidenceTests(unittest.TestCase):
    def test_blank_text_is_not_looked_up(self) -> None:
        source = Mock(spec=JapaneseJmDictSource)
        evidence = JmDictJapaneseTextEvidence(source)

        self.assertFalse(evidence.has_exact_entry("  "))
        source.lookup_entries.assert_not_called()

    def test_exact_expression_is_japanese_evidence(self) -> None:
        source = Mock(spec=JapaneseJmDictSource)
        source.lookup_entries.return_value = [
            {"expression": "\u732b"},
        ]
        evidence = JmDictJapaneseTextEvidence(source)

        self.assertTrue(evidence.has_exact_entry(" \u732b "))
        source.lookup_entries.assert_called_once_with(
            "\u732b",
            query="\u732b",
        )

    def test_nonmatching_resolution_is_not_exact_evidence(self) -> None:
        source = Mock(spec=JapaneseJmDictSource)
        source.lookup_entries.return_value = [
            {"expression": "\u5225\u306e\u8a9e"},
        ]
        evidence = JmDictJapaneseTextEvidence(source)

        self.assertFalse(evidence.has_exact_entry("\u732b"))


if __name__ == "__main__":
    unittest.main()
