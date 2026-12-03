"""Tests for Kaikki entry and pronunciation normalization."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from anki_builder_app.content.dictionaries import entries


FIXTURE_DIR = Path(__file__).parents[3] / "fixtures" / "wiktionary"


def _fixture(name: str) -> list[dict]:
    return [
        json.loads(line)
        for line in (FIXTURE_DIR / name).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class DictionaryEntryTests(unittest.TestCase):
    """Verify only canonical Standard Mandarin readings reach bundles."""

    def test_lookup_candidates_separate_authoritative_forms_from_heuristics(self) -> None:
        authoritative = entries.authoritative_lookup_candidates(
            "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86",
            "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86",
            "\u738b\u516b\u770b\u7eff\u8c46 \u5bf9\u4e0a\u773c\u4e86",
        )

        self.assertEqual(
            authoritative,
            [
                ("\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86", "exact"),
                ("\u738b\u516b\u770b\u7eff\u8c46 \u5bf9\u4e0a\u773c\u4e86", "script-variant"),
            ],
        )
        heuristic = entries.heuristic_lookup_candidates(authoritative)
        self.assertIn(
            ("\u738b\u516b\u770b\u7da0\u8c46\u2014\u2014\u5c0d\u4e0a\u773c\u4e86", "xiehouyu-separator"),
            heuristic,
        )
        self.assertIn(
            ("\u738b\u516b\u770b\u7da0\u8c46\u5c0d\u4e0a\u773c\u4e86", "space-removed"),
            heuristic,
        )

    def test_lookup_candidates_cover_punctuation_heuristics(self) -> None:
        authoritative = entries.authoritative_lookup_candidates("term\uff0cvalue\u3002", "", "")

        self.assertEqual(authoritative, [("term\uff0cvalue\u3002", "exact")])
        heuristic = entries.heuristic_lookup_candidates(authoritative)
        self.assertIn(("term\uff0cvalue", "terminal-punctuation-removed"), heuristic)
        self.assertIn(("term,value\u3002", "comma-width-changed"), heuristic)

    def test_normalize_pronunciation_removes_numeric_annotation(self) -> None:
        self.assertEqual(entries.normalize_pronunciation_value("  ha\u0300o   (hao\u2074) "), "h\u00e0o")

    def test_standard_extraction_excludes_regional_mandarin(self) -> None:
        hao_entries = _fixture("kaikki_hao.jsonl")

        self.assertEqual(entries.entry_pinyins(hao_entries[0]), ["h\u01ceo"])
        self.assertEqual(entries.entry_pinyins(hao_entries[1]), ["h\u00e0o"])

    def test_standard_duplicates_union_putonghua_and_guoyu_registers(self) -> None:
        cheap_entry = _fixture("kaikki_pianyi.jsonl")[0]

        options = entries.entry_pronunciation_options(cheap_entry)

        self.assertEqual([option.value for option in options], ["pi\u00e1nyi", "pi\u00e1ny\u00ed"])
        self.assertEqual(
            tuple(item.key for item in options[0].provenance),
            ("putonghua", "taiwan-variant", "standard"),
        )
        self.assertEqual(
            tuple(item.key for item in options[1].provenance),
            ("guoyu", "standard"),
        )

    def test_regional_variant_pronunciations_retain_their_origin(self) -> None:
        entry = {
            "sounds": [
                {
                    "zh_pron": "h\u00fap\u014d",
                    "tags": [
                        "Mandarin",
                        "Standard-Chinese",
                        "Mainland-China",
                        "standard",
                        "Pinyin",
                    ],
                },
                {
                    "zh_pron": "h\u00fab\u00f3",
                    "tags": [
                        "Mandarin",
                        "Standard-Chinese",
                        "Taiwan",
                        "standard",
                        "Pinyin",
                    ],
                },
                {
                    "zh_pron": "h\u00fap\u00f2",
                    "tags": [
                        "Mandarin",
                        "Standard-Chinese",
                        "Taiwan",
                        "variant",
                        "Pinyin",
                    ],
                },
                {
                    "zh_pron": "h\u00fap\u014d-neutral",
                    "tags": [
                        "Mandarin",
                        "Standard-Chinese",
                        "Mainland-China",
                        "Pinyin",
                    ],
                },
            ]
        }

        options = entries.entry_pronunciation_options(entry)

        self.assertEqual(
            [
                (option.value, tuple(item.key for item in option.provenance))
                for option in options
            ],
            [
                ("h\u00fap\u014d", ("putonghua",)),
                ("h\u00fab\u00f3", ("guoyu",)),
                ("h\u00fap\u00f2", ("taiwan-variant",)),
                ("h\u00fap\u014d-neutral", ("standard",)),
            ],
        )

    def test_non_mandarin_only_senses_are_excluded_conservatively(self) -> None:
        historical_entry = _fixture("kaikki_dafu.jsonl")[1]
        hao_entry = _fixture("kaikki_hao.jsonl")[0]

        self.assertEqual(
            [sense.definition for sense in entries.extract_sense_data(historical_entry)],
            ["grandee, official, minister"],
        )
        self.assertEqual(
            [sense.definition for sense in entries.extract_sense_data(hao_entry)],
            ["good; well"],
        )
        self.assertFalse(
            entries.sense_is_non_mandarin_only(
                {"glosses": ["a historical minister from Wu"]}
            )
        )

    def test_non_mandarin_only_examples_do_not_reach_bundle_fallback(self) -> None:
        entry = {
            "senses": [
                {
                    "glosses": ["Mandarin sense"],
                    "examples": [{"text": "mandarin example"}],
                },
                {
                    "glosses": ["Hokkien sense"],
                    "tags": ["Hokkien"],
                    "examples": [{"text": "hokkien example"}],
                },
            ]
        }

        self.assertTrue(entries.entry_has_mandarin_relevant_sense(entry))
        self.assertEqual(entries.example_texts_from_entry(entry), ["mandarin example"])


if __name__ == "__main__":
    unittest.main()
