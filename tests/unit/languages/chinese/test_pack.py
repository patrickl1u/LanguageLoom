"""Tests for the Chinese language pack."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries.entries import (
    mandarin_pronunciation_option,
)
from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySenseData,
    DictionarySeed,
    LanguagePackRegistry,
)
from anki_builder_app.languages.chinese.pack import ChineseLanguagePack


def _pack() -> ChineseLanguagePack:
    return ChineseLanguagePack(Mock(), Mock(), Mock(), Mock())


class ChineseLanguagePackTests(unittest.TestCase):
    """Verify the Chinese pack preserves current script lookup behavior."""

    def test_pack_requires_explicit_dictionary_source(self) -> None:
        with self.assertRaises(TypeError):
            ChineseLanguagePack()  # type: ignore[call-arg]

    def test_example_lookup_terms_include_input_and_script_variants(self) -> None:
        pack = _pack()

        terms = pack.example_lookup_terms(
            primary="\u8ffd\u5287",
            secondary="\u8ffd\u5267",
            term="\u8ffd\u5287",
        )

        self.assertEqual(terms, ["\u8ffd\u5287", "\u8ffd\u5267"])

    def test_lookup_terms_are_deduplicated(self) -> None:
        pack = _pack()

        terms = pack.lookup_terms("\u8ffd\u5287")

        self.assertEqual(terms, ["\u8ffd\u5287", "\u8ffd\u5267"])

    def test_format_example_html_escapes_and_highlights_target(self) -> None:
        pack = _pack()

        result = pack.format_example_html(
            "\u6211\u559c\u6b61\u8ffd\u5287 & snacks",
            "\u8ffd\u5287",
            "\u8ffd\u5267",
        )

        self.assertEqual(
            result,
            "\u6211\u559c\u6b61<b><span style=\"color: #e8a0a0;\">\u8ffd\u5287</span></b> &amp; snacks",
        )

    def test_prepare_word_audio_input_handles_pure_tone_numbers(self) -> None:
        pack = _pack()

        prepared = pack.prepare_word_audio_input("li3ji5")

        self.assertEqual(prepared.display_pronunciation, "l\u01d0 ji")
        self.assertEqual(prepared.tts_input, "LI3JI5")
        self.assertEqual(prepared.anki_field_updates, {"Pinyin": "l\u01d0 ji"})

    def test_prepare_word_audio_input_handles_spaced_tone_numbers(self) -> None:
        pack = _pack()

        prepared = pack.prepare_word_audio_input("zha4 yan4")

        self.assertEqual(prepared.tts_input, "ZHA4YAN4")

    def test_prepare_word_audio_input_preserves_mixed_hanzi_and_pinyin(self) -> None:
        pack = _pack()

        self.assertEqual(pack.prepare_word_audio_input("\u7406ji5").tts_input, "\u7406JI5")
        self.assertEqual(pack.prepare_word_audio_input("li3\u8bb0").tts_input, "LI3\u8bb0")
        self.assertEqual(pack.prepare_word_audio_input("\u793c ji5").tts_input, "\u793cJI5")
        self.assertEqual(pack.prepare_word_audio_input("\u7406ji5").anki_field_updates, {})

    def test_prepare_sentence_audio_input_preserves_indextts_language_tags(self) -> None:
        pack = _pack()
        value = "|en:CO2|\u4f3c\u4e4e\u662f\u6240\u6392\u653e\u7684\u6700\u91cd\u8981\u7684\u6e29\u5ba4\u6c14\u4f53\u3002"

        self.assertEqual(pack.prepare_sentence_audio_input(value), value)

    def test_prepare_sentence_audio_input_converts_pinyin_hints_but_keeps_punctuation(self) -> None:
        pack = _pack()

        self.assertEqual(
            pack.prepare_sentence_audio_input("\u6211\u5403 li3 ji5\u3002"),
            "\u6211\u5403LI3JI5\u3002",
        )

    def test_generated_word_audio_input_uses_primary_and_pronunciation(self) -> None:
        pack = _pack()

        prepared = pack.generated_word_audio_input(
            primary="\u8ffd\u5287",
            term="term",
            pronunciation="zhui1 ju4",
        )

        self.assertEqual(prepared.term_text, "\u8ffd\u5287")
        self.assertEqual(prepared.pronunciation_hint, "zhui1 ju4")

    def test_generated_sentence_audio_input_strips_example_html(self) -> None:
        pack = _pack()

        prepared = pack.generated_sentence_audio_input(
            example_html="\u6211<b>\u559c\u6b61</b>\u8ffd\u5287",
            primary="\u8ffd\u5287",
            term="term",
            pronunciation="zhui1 ju4",
        )

        self.assertEqual(prepared.sentence_text, "\u6211\u559c\u6b61\u8ffd\u5287")
        self.assertEqual(prepared.term_text, "\u8ffd\u5287")
        self.assertEqual(prepared.pronunciation_hint, "zhui1 ju4")

    def test_generated_sentence_audio_input_prefers_visible_secondary_form(self) -> None:
        pack = _pack()

        prepared = pack.generated_sentence_audio_input(
            example_html="\u4ed6\u7684\u6001\u5ea6\u5f88\u52a1\u5b9e\u3002",
            primary="\u52d9\u5be6",
            term="\u52a1\u5b9e",
            pronunciation="wu4 shi2",
        )

        self.assertEqual(prepared.sentence_text, "\u4ed6\u7684\u6001\u5ea6\u5f88\u52a1\u5b9e\u3002")
        self.assertEqual(prepared.term_text, "\u52a1\u5b9e")
        self.assertEqual(prepared.pronunciation_hint, "wu4 shi2")

    def test_translation_pronunciation_audio_input_preserves_sentence_only_cache_shape(self) -> None:
        pack = _pack()

        prepared = pack.translation_pronunciation_audio_input("\u52d9\u5be6")

        self.assertEqual(prepared.sentence_text, "\u52d9\u5be6")
        self.assertEqual(prepared.term_text, "")
        self.assertEqual(prepared.pronunciation_hint, "")

    def test_dictionary_methods_delegate_to_chinese_sources(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.chinese.pack.resolve_entries",
            return_value=DictionaryLookupResult(
                requested_term="term",
                match=DictionaryMatch("matched", ({"word": "term"},), "exact"),
            ),
        ) as resolve_entries, patch(
            "anki_builder_app.languages.chinese.pack.best_cedict",
            return_value=(["definition"], "pin1"),
        ) as best_cedict, patch(
            "anki_builder_app.languages.chinese.pack.useful_alt_forms",
            return_value=["alt"],
        ) as useful_alt_forms:
            self.assertEqual(
                pack.dictionary_lookup(
                    "term",
                    policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
                ),
                DictionaryLookupResult(
                    requested_term="term",
                    match=DictionaryMatch("matched", ({"word": "term"},), "exact"),
                ),
            )
            self.assertEqual(
                pack.dictionary_seed("trad", "simp", "term"),
                DictionarySeed(definitions=("definition",), pronunciation="pin1"),
            )
            self.assertEqual(pack.alternate_forms("term", "trad", "simp"), ["alt"])
            self.assertEqual(
                pack.missing_entry_redirect_candidates(
                    "term",
                    "trad",
                    "simp",
                    ["alt"],
                ),
                ["alt"],
            )

        resolve_entries.assert_called_once_with(
            "term",
            pack.kaikki_source,
            policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
        )
        best_cedict.assert_called_once_with("trad", "simp", "term", pack.cedict_source)
        useful_alt_forms.assert_called_once_with(
            "term",
            "trad",
            "simp",
            pack.kaikki_source,
            pack.cedict_source,
            pack.unihan_source,
        )

    def test_dictionary_bundles_delegate_to_chinese_bundle_builder(self) -> None:
        pack = _pack()
        built_bundles = [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("definition",),
                example_text="",
                pronunciation="pin1",
                source_url="https://example.invalid/source",
                entries=(),
            )
        ]

        with patch(
            "anki_builder_app.languages.chinese.pack.build_bundles",
            return_value=built_bundles,
        ) as build_bundles:
            result = pack.dictionary_bundles(
                [{"word": "term"}],
                "term",
                "trad",
                "simp",
                "matched",
                DictionarySeed(definitions=("fallback",), pronunciation="pin1"),
            )

        self.assertIs(result, built_bundles)
        build_bundles.assert_called_once_with(
            [{"word": "term"}],
            "term",
            "trad",
            "simp",
            "matched",
        )

    def test_dictionary_bundles_create_normalized_cedict_fallback(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.chinese.pack.build_bundles",
            return_value=[],
        ) as build_bundles, patch.object(
            ChineseLanguagePack,
            "normalize_pronunciation",
            return_value="normalized-pron",
        ) as normalize_pronunciation:
            result = pack.dictionary_bundles(
                [],
                "term",
                "trad",
                "simp",
                "matched",
                DictionarySeed(
                    definitions=("fallback definition",),
                    pronunciation="raw-pron",
                    part_of_speech_label="Verb",
                ),
            )

        self.assertEqual(
            result,
            [
                DictionaryBundle(
                    part_of_speech_key="",
                    part_of_speech_label="Verb",
                    definitions=("fallback definition",),
                    example_text="",
                    pronunciation="normalized-pron",
                    source_url="",
                    senses=(
                        DictionarySenseData(
                            "fallback definition",
                            (mandarin_pronunciation_option("normalized-pron"),),
                        ),
                    ),
                    pronunciation_options=(
                        mandarin_pronunciation_option("normalized-pron"),
                    ),
                    entries=(),
                )
            ],
        )
        build_bundles.assert_called_once_with([], "term", "trad", "simp", "matched")
        normalize_pronunciation.assert_called_once_with("raw-pron", "trad")

    def test_dictionary_source_url_uses_kaikki_only_for_dictionary_entries(self) -> None:
        pack = _pack()

        with patch.object(
            pack.kaikki_source,
            "html_url",
            return_value="https://example.invalid/matched",
        ) as kaikki_html_url:
            self.assertEqual(
                pack.dictionary_source_url("matched", has_entries=True),
                "https://example.invalid/matched",
            )
            self.assertEqual(pack.dictionary_source_url("matched", has_entries=False), "")

        kaikki_html_url.assert_called_once_with("matched")

    def test_usage_notes_prefers_dictionary_entry_notes(self) -> None:
        pack = _pack()
        bundles = [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("definition",),
                example_text="",
                pronunciation="pin1",
                source_url="",
                entries=(
                    {
                        "notes": [{"note": "entry <note>"}],
                        "senses": [{"notes": ["sense note"]}],
                    },
                ),
            )
        ]

        self.assertEqual(pack.usage_notes(bundles, "trad", "term"), "entry &lt;note&gt;<br>sense note")

        pack.wiktionary_source.fetch_usage_notes.assert_not_called()

    def test_usage_notes_falls_back_to_wiktionary_notes(self) -> None:
        pack = _pack()
        pack.wiktionary_source.fetch_usage_notes.return_value = "raw <note>"

        self.assertEqual(pack.usage_notes([], "trad", "term"), "raw &lt;note&gt;")

        pack.wiktionary_source.fetch_usage_notes.assert_called_once_with("trad")

    def test_canonical_lookup_term_returns_traditional_of_simplified_form(self) -> None:
        pack = _pack()

        self.assertEqual(pack.secondary_form("\u8ffd\u5287"), "\u8ffd\u5267")
        self.assertEqual(pack.canonical_lookup_term("\u8ffd\u5267"), "\u8ffd\u5287")

    def test_registry_returns_configured_pack_by_id(self) -> None:
        pack = _pack()
        registry = LanguagePackRegistry({pack.pack_id: pack})

        self.assertIs(registry.get("chinese"), pack)
        with self.assertRaisesRegex(ValueError, "unknown language pack"):
            registry.get("missing")


if __name__ == "__main__":
    unittest.main()
