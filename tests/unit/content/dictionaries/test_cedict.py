from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from anki_builder_app.content.dictionaries.cedict import CedictSource


class CedictTests(unittest.TestCase):
    def test_source_requires_explicit_path(self) -> None:
        with self.assertRaises(TypeError):
            CedictSource()  # type: ignore[call-arg]

    def test_source_indexes_traditional_and_simplified_forms(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "cedict.u8"
            path.write_text(
                "# comment\n"
                "\n"
                "\u8a8d\u540c \u8ba4\u540c [ren4 tong2] /to approve of/to identify with/\n"
                "bad line\n"
                "\u4f60 \u4f60 [ni3] /you/\n",
                encoding="utf-8",
            )

            index = CedictSource(path).load()

        self.assertEqual(index["\u8a8d\u540c"][0]["simp"], "\u8ba4\u540c")
        self.assertEqual(index["\u8ba4\u540c"][0]["trad"], "\u8a8d\u540c")
        self.assertEqual(index["\u4f60"][0]["glosses"], ["you"])
        self.assertNotIn("bad", index)

    def test_missing_file_returns_cached_empty_index(self) -> None:
        with TemporaryDirectory() as temp_dir:
            source = CedictSource(Path(temp_dir) / "missing.u8")
            with patch("builtins.print") as printed:
                first = source.load()
                second = source.load()

        self.assertIs(first, second)
        self.assertEqual(first, {})
        printed.assert_called_once()

    def test_lookup_helpers_merge_deduped_definitions_and_pinyin(self) -> None:
        source = CedictSource(Path("unused"))
        source._index = {
            "\u8a8d\u540c": [
                {
                    "trad": "\u8a8d\u540c",
                    "simp": "\u8ba4\u540c",
                    "pinyin": "ren4 tong2",
                    "glosses": ["to approve of", "to identify with", "extra"],
                },
                {
                    "trad": "\u8a8d\u540c",
                    "simp": "\u8ba4\u540c",
                    "pinyin": "ren4 tong2",
                    "glosses": ["To Approve Of", "to identify with"],
                },
            ],
            "\u8ba4\u540c": [
                {
                    "trad": "\u8a8d\u540c",
                    "simp": "\u8ba4\u540c",
                    "pinyin": "ren4 tong2",
                    "glosses": ["recognition"],
                }
            ],
        }

        definitions, pinyin = source.lookup("\u8a8d\u540c")
        best_defs, best_pinyin = source.best("\u8a8d\u540c", "\u8ba4\u540c", "")

        self.assertEqual(definitions, ["to approve of ; to identify with"])
        self.assertEqual(pinyin, "ren4 tong2")
        self.assertEqual(best_defs, ["to approve of ; to identify with", "recognition"])
        self.assertEqual(best_pinyin, "ren4 tong2")

    def test_real_glosses_filters_redirects_and_char_variants_returns_other_forms(self) -> None:
        source = CedictSource(Path("unused"))
        source._index = {
            "\u9ad4": [
                {
                    "trad": "\u9ad4",
                    "simp": "\u4f53",
                    "pinyin": "ti3",
                    "glosses": ["variant of \u9ad4|\u4f53", "body"],
                },
                {
                    "trad": "\u9ad4",
                    "simp": "\u4f53",
                    "pinyin": "ti3",
                    "glosses": ["See also", "Body"],
                },
            ],
        }

        self.assertEqual(source.real_glosses("\u9ad4"), ["body"])
        self.assertEqual(source.char_variants("\u9ad4"), {"\u4f53"})


if __name__ == "__main__":
    unittest.main()
