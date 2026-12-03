"""Tests for shared language-pack value contracts."""

from __future__ import annotations

import unittest

from anki_builder_app.languages import (
    LanguagePack,
    PronunciationOption,
    PronunciationProvenance,
    merge_pronunciation_options,
)


class PronunciationOptionTests(unittest.TestCase):
    def test_merge_preserves_first_value_and_distinct_provenance(self) -> None:
        register = PronunciationProvenance(
            "register",
            "standard",
            "Standard",
        )
        usage = PronunciationProvenance(
            "usage",
            "obsolete",
            "Obsolete",
        )

        merged = merge_pronunciation_options(
            (
                PronunciationOption(" Reading ", (register,)),
                PronunciationOption(" ", (usage,)),
            ),
            (
                PronunciationOption("reading", (register, usage)),
            ),
        )

        self.assertEqual(
            merged,
            (
                PronunciationOption(
                    "Reading",
                    (register, usage),
                ),
            ),
        )


class LanguagePackContractTests(unittest.TestCase):
    def test_base_pack_requires_explicit_missing_entry_redirect_policy(
        self,
    ) -> None:
        with self.assertRaises(NotImplementedError):
            LanguagePack().missing_entry_redirect_candidates(
                "term",
                "primary",
                "secondary",
                ["alternate"],
            )

    def test_base_pack_has_no_native_add_card_example(self) -> None:
        self.assertIsNone(
            LanguagePack().add_card_example(
                term="term",
                primary="primary",
                secondary="secondary",
                pos_label="Noun",
                definitions=("definition",),
            )
        )


if __name__ == "__main__":
    unittest.main()
