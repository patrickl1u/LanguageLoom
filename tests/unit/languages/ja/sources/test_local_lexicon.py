"""Tests for the built-in Japanese lexicon."""

from __future__ import annotations

import unittest

from anki_builder_app.languages.ja.sources import local_lexicon


class JapaneseLocalLexiconTests(unittest.TestCase):
    def test_lookup_accepts_expression_and_kana_and_returns_copy(self) -> None:
        expression = local_lexicon.local_entry_for(" 猫 ")
        kana = local_lexicon.local_entry_for("ねこ")

        self.assertEqual(expression, kana)
        assert expression is not None
        expression["expression"] = "changed"
        self.assertEqual(local_lexicon.LEXICON["猫"]["expression"], "猫")
        self.assertIsNone(local_lexicon.local_entry_for("missing"))

    def test_useful_alt_forms_deduplicates_primary_and_reading(self) -> None:
        self.assertEqual(local_lexicon.useful_alt_forms("猫", "猫", "ねこ"), ["ねこ"])
        self.assertEqual(local_lexicon.useful_alt_forms("missing", "missing", "kana"), ["kana"])


if __name__ == "__main__":
    unittest.main()
