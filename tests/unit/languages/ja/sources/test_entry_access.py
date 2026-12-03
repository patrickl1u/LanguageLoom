"""Tests for Japanese dictionary-entry normalization."""

from __future__ import annotations

import unittest

from anki_builder_app.languages import (
    DictionarySenseData,
    PronunciationOption,
    PronunciationProvenance,
)
from anki_builder_app.languages.ja.sources.entry_access import (
    content_entries,
    entry_alt_forms,
    entry_definition_source,
    entry_definitions,
    entry_example,
    entry_example_source,
    entry_kana,
    entry_pos_key,
    entry_pos_label,
    entry_pronunciation_options,
    entry_sense_data,
    entry_source,
    entry_source_url,
    entry_with_source,
    entry_word,
    is_suru_verb,
    ruby_reading,
)
from anki_builder_app.languages.ja.sources.labels import SOURCE_JMDICT, SOURCE_KAIKKI, SOURCE_LEXICON


class JapaneseEntryAccessTests(unittest.TestCase):
    def test_source_word_and_content_helpers_apply_fallbacks(self) -> None:
        original = {"word": " word ", "pos": "character"}
        copied = entry_with_source(original, SOURCE_JMDICT)

        self.assertNotIn("_source", original)
        self.assertEqual(entry_source(copied), SOURCE_JMDICT)
        self.assertEqual(entry_source({"lang_code": "ja"}), SOURCE_KAIKKI)
        self.assertEqual(entry_source({}), SOURCE_LEXICON)
        self.assertEqual(entry_word({"_display_word": " display ", "word": "word"}), "display")
        self.assertEqual(content_entries([original]), [original])
        content = {"word": "content", "pos": "noun"}
        self.assertEqual(content_entries([original, content]), [content])

    def test_entry_kana_uses_direct_word_template_ruby_then_sound(self) -> None:
        self.assertEqual(entry_kana({"kana": "ねこ"}), "ねこ")
        self.assertEqual(entry_kana({"word": "ねこ"}), "ねこ")
        self.assertEqual(
            entry_kana({"head_templates": [{"args": {"kana": "ネコ"}}]}),
            "ネコ",
        )
        self.assertEqual(
            entry_kana({"forms": [{"tags": ["canonical"], "ruby": [["猫", "ねこ"]]}]}),
            "ねこ",
        )
        self.assertEqual(entry_kana({"sounds": [{"other": "ネコ"}]}), "ネコ")
        self.assertEqual(entry_kana({}), "")

    def test_reading_metadata_prefers_source_projection_and_has_plain_fallback(self) -> None:
        provenance = PronunciationProvenance(
            "spelling",
            "restriction:\u732b",
            "Only with \u732b",
        )
        option = PronunciationOption("\u306d\u3053", (provenance,))
        sense = DictionarySenseData("cat", (option,))
        projected = {
            "kana": "\u30cd\u30b3",
            "_pronunciation_options": (option, "invalid"),
            "_sense_data": (sense, "invalid"),
        }

        self.assertEqual(entry_pronunciation_options(projected), (option,))
        self.assertEqual(entry_sense_data(projected), (sense,))
        self.assertEqual(
            entry_pronunciation_options({"kana": "\u30cd\u30b3"}),
            (PronunciationOption("\u30cd\u30b3"),),
        )
        self.assertEqual(entry_sense_data({}), ())

    def test_alt_forms_expand_suru_and_filter_romanization_and_conjugations(self) -> None:
        entry = {
            "pos": "verb",
            "senses": [{"tags": ["suru"]}],
            "alt_forms": ["別形"],
            "forms": [
                {"form": "代替", "tags": ["alternative"]},
                {"form": "daitai", "tags": ["romanization"]},
                {"form": "活用", "tags": ["kanji"], "source": "conjugation"},
            ],
        }

        forms = entry_alt_forms(entry, "勉強", "べんきょう")

        self.assertEqual(forms, ["べんきょう", "別形", "勉強する", "べんきょうする", "代替"])
        self.assertTrue(is_suru_verb(entry))
        self.assertTrue(is_suru_verb({"pos": "Suru Verb"}))
        self.assertTrue(is_suru_verb({"pos": "verb", "head_templates": [{"name": "ja-suru"}]}))
        self.assertFalse(is_suru_verb({"pos": "noun"}))

    def test_pos_definition_and_example_helpers_normalize_senses(self) -> None:
        entry = {
            "pos": "noun",
            "etymology_number": "2",
            "senses": [
                {
                    "glosses": [" first ", "first", "second"],
                    "examples": [
                        {"type": "quotation", "text": "skip"},
                        {"text": "例文", "english": "example"},
                    ],
                }
            ],
        }

        self.assertEqual(entry_pos_label(entry), "Noun")
        self.assertEqual(entry_pos_label({"pos": "Verb", "_source": SOURCE_JMDICT}), "Verb")
        self.assertEqual(entry_pos_key(entry), "noun_2")
        self.assertEqual(entry_pos_key({"pos_key": "custom"}), "custom")
        self.assertEqual(entry_definitions(entry), ["first", "second"])
        self.assertEqual(entry_definitions({"definitions": ["direct", "direct"]}), ["direct"])
        self.assertEqual(entry_example(entry), ("例文", "example"))
        self.assertEqual(entry_example({"example": "direct", "translation": "translation"}), ("direct", "translation"))

    def test_provenance_urls_and_ruby_reading_handle_source_shapes(self) -> None:
        jmdict = {"_source": SOURCE_JMDICT, "source_url": "https://example.test"}
        kaikki = {"_source": SOURCE_KAIKKI, "word": "猫"}
        lexicon = {"_source": SOURCE_LEXICON}

        self.assertEqual(entry_definition_source(jmdict), SOURCE_JMDICT)
        self.assertEqual(entry_example_source(kaikki), SOURCE_KAIKKI)
        self.assertEqual(entry_definition_source(lexicon), SOURCE_LEXICON)
        self.assertEqual(entry_source_url(jmdict, "猫"), "https://example.test")
        self.assertIn("%E7%8C%AB", entry_source_url(kaikki, "猫"))
        self.assertEqual(entry_source_url(lexicon, "猫"), "")
        self.assertEqual(ruby_reading([["猫", "ネコ"], ["x"]]), "ネコ")
        self.assertEqual(ruby_reading("bad"), "")
        self.assertEqual(ruby_reading([["猫", "not-kana"]]), "")


if __name__ == "__main__":
    unittest.main()
