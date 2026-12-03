"""Tests for Japanese sense-bundle construction."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from anki_builder_app.languages.ja.operations import sense_bundles
from anki_builder_app.languages.ja.sources.labels import SOURCE_JMDICT
from anki_builder_app.languages.packs import (
    DictionarySenseData,
    PronunciationOption,
    PronunciationProvenance,
)


class JapaneseSenseBundleTests(unittest.TestCase):
    def test_build_bundles_skips_empty_entries_and_projects_dictionary_data(self) -> None:
        entries = [
            {"word": "", "pos": "noun"},
            {
                "expression": "猫",
                "kana": "ねこ",
                "pos": "Noun",
                "definitions": ["cat"],
                "example": "猫です。",
                "source_url": "url",
                "_source": SOURCE_JMDICT,
            },
        ]

        bundles = sense_bundles.build_sense_bundles(entries, "猫", "", "", "猫")

        self.assertEqual(len(bundles), 1)
        self.assertEqual(bundles[0].definitions, ("cat",))
        self.assertEqual(bundles[0].pronunciation, "ねこ")
        self.assertEqual(
            bundles[0].pronunciation_options,
            (PronunciationOption("ねこ"),),
        )
        self.assertEqual(bundles[0].source_url, "url")

    def test_build_bundles_preserves_jmdict_sense_reading_associations(self) -> None:
        restricted = PronunciationOption(
            "\u3053\u3093\u306b\u3061",
            (
                PronunciationProvenance(
                    "spelling",
                    "restriction:\u4eca\u65e5",
                    "Only with \u4eca\u65e5",
                ),
            ),
        )
        ordinary = PronunciationOption("\u304d\u3087\u3046")
        senses = (
            DictionarySenseData("today", (ordinary,)),
            DictionarySenseData("the present day", (restricted,)),
        )
        entry = {
            "expression": "\u4eca\u65e5",
            "kana": "\u304d\u3087\u3046",
            "pos": "Noun",
            "definitions": ["today", "the present day"],
            "source_url": "https://example.invalid/today",
            "_source": SOURCE_JMDICT,
            "_pronunciation_options": (ordinary, restricted),
            "_sense_data": senses,
        }

        bundles = sense_bundles.build_sense_bundles(
            [entry],
            "\u4eca\u65e5",
            "\u4eca\u65e5",
            "\u304d\u3087\u3046",
            "\u4eca\u65e5",
        )

        self.assertEqual(len(bundles), 1)
        self.assertEqual(bundles[0].senses, senses)
        self.assertEqual(
            bundles[0].pronunciation_options,
            (ordinary, restricted),
        )

    def test_build_bundles_excludes_entries_for_other_headwords(self) -> None:
        entries = [
            {
                "expression": "\u6c34\u5206",
                "kana": "\u3059\u3044\u3076\u3093",
                "pos": "Noun",
                "definitions": ["water; liquid"],
                "source_url": "https://example.invalid/moisture",
                "_source": SOURCE_JMDICT,
            },
            {
                "expression": "\u304a\u6c34",
                "kana": "\u304a\u307f\u305a",
                "pos": "Noun",
                "definitions": ["drinking water"],
                "source_url": "https://example.invalid/water",
                "_source": SOURCE_JMDICT,
            },
        ]

        bundles = sense_bundles.build_sense_bundles(
            entries,
            "water",
            "\u6c34\u5206",
            "\u3059\u3044\u3076\u3093",
            "water",
        )

        self.assertEqual(len(bundles), 1)
        self.assertEqual(bundles[0].definitions, ("water; liquid",))
        self.assertEqual(bundles[0].pronunciation, "\u3059\u3044\u3076\u3093")
        self.assertEqual(bundles[0].source_url, "https://example.invalid/moisture")

    def test_fallback_bundle_and_reading_use_morphology(self) -> None:
        with patch.object(sense_bundles.morphology, "reading_for_text", return_value="ねこ"):
            definitions, reading = sense_bundles.fallback_definitions("猫", "", "term")
            self.assertEqual((definitions, reading), ([], "ねこ"))
            self.assertEqual(sense_bundles.normalize_reading("", "猫"), "ねこ")
        with patch.object(sense_bundles.morphology, "pos_label_for_text", return_value="Noun"):
            bundle = sense_bundles.fallback_bundle(["cat"], "ねこ", "猫", "term")
        self.assertEqual((bundle.part_of_speech_key, bundle.part_of_speech_label), ("noun", "Noun"))


if __name__ == "__main__":
    unittest.main()
