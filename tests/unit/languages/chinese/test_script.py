"""Tests for Chinese script conversion wrappers."""

from __future__ import annotations

import unittest

from anki_builder_app.languages.chinese.script import lookup_variants, to_simplified, to_traditional


class ChineseScriptTests(unittest.TestCase):
    def test_lookup_variants_dedupes_input_traditional_and_simplified(self) -> None:
        self.assertEqual(lookup_variants("认同"), ["认同", "認同"])
        self.assertEqual(lookup_variants("認同"), ["認同", "认同"])

    def test_script_conversion_round_trip_for_common_word(self) -> None:
        self.assertEqual(to_simplified("認同"), "认同")
        self.assertEqual(to_traditional("认同"), "認同")


if __name__ == "__main__":
    unittest.main()
