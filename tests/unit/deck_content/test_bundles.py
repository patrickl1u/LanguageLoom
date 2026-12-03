"""Tests for builder POS bundle construction."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from anki_builder_app.deck_content.bundles import build_bundles, coerce_etymology_number


FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "wiktionary"


def _fixture(name: str) -> list[dict]:
    return [
        json.loads(line)
        for line in (FIXTURE_DIR / name).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class BuilderBundleTests(unittest.TestCase):
    """Verify dictionary entries are normalized before bundle assembly."""

    def test_build_bundles_accepts_string_etymology_number(self) -> None:
        entries = [
            {
                "word": "若干",
                "pos": "determiner",
                "etymology_number": "1",
                "senses": [
                    {
                        "glosses": ["a certain number or amount"],
                        "examples": [{"text": "若干问题仍然需要讨论。"}],
                    }
                ],
                "sounds": [
                    {
                        "zh_pron": "ruò gān",
                        "tags": ["Mandarin", "Pinyin"],
                    }
                ],
            }
        ]

        bundles = build_bundles(entries, "若干", "若干", "若干", "若干")

        self.assertEqual(len(bundles), 1)
        self.assertEqual(bundles[0].part_of_speech_key, "determiner")
        self.assertEqual(bundles[0].pronunciation, "ruò gān")
        self.assertEqual(bundles[0].definitions, ("a certain number or amount",))

    def test_coerce_etymology_number_extracts_digits_from_label(self) -> None:
        self.assertEqual(coerce_etymology_number("Etymology 2"), 2)
        self.assertEqual(coerce_etymology_number(None), 0)

    def test_dafu_preserves_entry_readings_and_excludes_hakka_sense(self) -> None:
        bundles = build_bundles(
            _fixture("kaikki_dafu.jsonl"),
            "\u5927\u592b",
            "\u5927\u592b",
            "\u5927\u592b",
            "\u5927\u592b",
        )

        by_pos = {bundle.part_of_speech_key: bundle for bundle in bundles}
        noun = by_pos["noun"]
        name = by_pos["name"]
        self.assertEqual(noun.pronunciation, "d\u00e0ifu")
        self.assertEqual(name.pronunciation, "d\u00e0f\u016b")
        self.assertEqual(
            [(sense.definition, [option.value for option in sense.pronunciation_options]) for sense in noun.senses],
            [
                ("(colloquial) (medical) doctor", ["d\u00e0ifu"]),
                ("grandee, official, minister", ["d\u00e0f\u016b"]),
            ],
        )
        self.assertNotIn("large, dry field", noun.definitions)
        self.assertEqual(name.definitions, ("a surname",))

    def test_hao_bundles_keep_only_standard_lexical_readings(self) -> None:
        bundles = build_bundles(
            _fixture("kaikki_hao.jsonl"),
            "\u597d",
            "\u597d",
            "\u597d",
            "\u597d",
        )

        by_pos = {bundle.part_of_speech_key: bundle for bundle in bundles}
        self.assertEqual(by_pos["adj"].pronunciation_options[0].value, "h\u01ceo")
        self.assertEqual(by_pos["verb"].pronunciation_options[0].value, "h\u00e0o")
        all_values = {
            option.value
            for bundle in bundles
            for option in bundle.pronunciation_options
        }
        self.assertEqual(all_values, {"h\u01ceo", "h\u00e0o"})

    def test_pianyi_keeps_register_alternatives_on_source_senses(self) -> None:
        bundles = build_bundles(
            _fixture("kaikki_pianyi.jsonl"),
            "\u4fbf\u5b9c",
            "\u4fbf\u5b9c",
            "\u4fbf\u5b9c",
            "\u4fbf\u5b9c",
        )

        by_pos = {bundle.part_of_speech_key: bundle for bundle in bundles}
        adjective = by_pos["adj"]
        noun = by_pos["noun"]
        self.assertEqual(adjective.pronunciation, "pi\u00e1nyi")
        by_definition = {sense.definition: sense for sense in adjective.senses}
        self.assertEqual(
            [option.value for option in by_definition["cheap; inexpensive"].pronunciation_options],
            ["pi\u00e1nyi", "pi\u00e1ny\u00ed"],
        )
        self.assertEqual(
            [option.value for option in by_definition["convenient; handy"].pronunciation_options],
            ["bi\u00e0ny\u00ed"],
        )
        self.assertEqual(
            [option.value for option in noun.senses[0].pronunciation_options],
            ["pi\u00e1nyi", "pi\u00e1ny\u00ed"],
        )

    def test_duplicate_definitions_union_their_associated_readings(self) -> None:
        source_entries = [
            {
                "pos": "noun",
                "senses": [{"glosses": ["shared definition"]}],
                "sounds": [
                    {"zh_pron": reading, "tags": ["Mandarin", "Standard", "Pinyin"]}
                ],
            }
            for reading in ("d\u00fa", "d\u00f2u")
        ]

        bundle = build_bundles(source_entries, "term", "term", "term", "term")[0]

        self.assertEqual(bundle.definitions, ("shared definition",))
        self.assertEqual(
            [option.value for option in bundle.senses[0].pronunciation_options],
            ["d\u00fa", "d\u00f2u"],
        )


if __name__ == "__main__":
    unittest.main()
