"""Tests for Japanese language pack behavior."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from anki_builder_app.languages import (
    DictionaryBundle,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    DictionarySenseData,
    DictionarySuggestion,
    LanguageExample,
)
from anki_builder_app.languages.ja.language_pack import JapaneseLanguagePack
from anki_builder_app.languages.ja.analysis.morphology import JapaneseToken
from anki_builder_app.languages.ja.operations.examples import ExampleCandidate
from anki_builder_app.languages.ja.operations.lookup import EntryResolution
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource


def _pack() -> JapaneseLanguagePack:
    return JapaneseLanguagePack(Mock(), Mock(spec=JapaneseJmDictSource))


class JapaneseLanguagePackTests(unittest.TestCase):
    """Verify Japanese-specific TTS preparation."""

    def test_pack_requires_explicit_dictionary_source(self) -> None:
        with self.assertRaises(TypeError):
            JapaneseLanguagePack()  # type: ignore[call-arg]

    def test_script_forms_preserve_entry_alternates(self) -> None:
        forms = _pack().script_forms(
            "\u732b",
            [
                {
                    "expression": "\u732b",
                    "kana": "\u306d\u3053",
                    "alt_forms": ["\u30cd\u30b3"],
                }
            ],
            "\u732b",
        )

        self.assertEqual(forms.primary, "\u732b")
        self.assertEqual(forms.secondary, "\u306d\u3053")
        self.assertEqual(forms.alternates, ("\u306d\u3053", "\u30cd\u30b3"))

    def test_dictionary_lookup_delegates_to_japanese_resolution(self) -> None:
        pack = _pack()
        entry = {"expression": "\u732b"}

        with patch(
            "anki_builder_app.languages.ja.language_pack.lookup_ops.resolve_term",
            return_value=EntryResolution([entry], "\u732b"),
        ) as resolve_term:
            result = pack.dictionary_lookup(
                "\u732b",
                policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(
                requested_term="\u732b",
                match=DictionaryMatch("\u732b", (entry,), "exact"),
            ),
        )
        resolve_term.assert_called_once_with(
            "\u732b",
            pack.kaikki_source,
            pack.jmdict_source,
        )

    def test_dictionary_lookup_returns_no_match_for_empty_resolution(
        self,
    ) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.ja.language_pack.lookup_ops.resolve_term",
            return_value=EntryResolution([], "\u672a\u77e5"),
        ):
            result = pack.dictionary_lookup(
                "\u672a\u77e5",
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(requested_term="\u672a\u77e5"),
        )

    def test_dictionary_lookup_does_not_replace_phrase_with_subterm(
        self,
    ) -> None:
        pack = _pack()
        pack.jmdict_source.lookup_entries.return_value = []
        pack.kaikki_source.fetch_entries.return_value = []
        tokens = [
            JapaneseToken(
                "\u3053\u306e",
                "\u3053\u306e",
                "\u6b64\u306e",
                "\u3053\u306e",
                ("\u9023\u4f53\u8a5e",),
            ),
            JapaneseToken(
                "\u8150\u3063",
                "\u8150\u308b",
                "\u8150\u308b",
                "\u304f\u3055\u3063",
                ("\u52d5\u8a5e",),
            ),
            JapaneseToken(
                "\u305f",
                "\u305f",
                "\u305f",
                "\u305f",
                ("\u52a9\u52d5\u8a5e",),
            ),
            JapaneseToken(
                "\u4e16\u754c",
                "\u4e16\u754c",
                "\u4e16\u754c",
                "\u305b\u304b\u3044",
                ("\u540d\u8a5e",),
            ),
        ]

        with patch(
            "anki_builder_app.languages.ja.analysis.morphology.tokenize",
            return_value=tokens,
        ):
            result = pack.dictionary_lookup(
                "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(
                requested_term="\u3053\u306e\u8150\u3063\u305f\u4e16\u754c"
            ),
        )
        pack.jmdict_source.lookup_entries.assert_called_once_with(
            "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
            query="\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
        )
        pack.kaikki_source.fetch_entries.assert_called_once_with(
            "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c"
        )

    def test_missing_entry_redirect_candidates_do_not_use_generated_kana(
        self,
    ) -> None:
        pack = _pack()

        candidates = pack.missing_entry_redirect_candidates(
            "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
            "\u3053\u306e\u8150\u3063\u305f\u4e16\u754c",
            "\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044",
            ["\u3053\u306e\u304f\u3055\u3063\u305f\u305b\u304b\u3044"],
        )

        self.assertEqual(candidates, [])

    def test_dictionary_lookup_returns_morphology_resolution_as_suggestion(self) -> None:
        pack = _pack()
        entry = {"expression": "\u98df\u3079\u308b"}

        with patch(
            "anki_builder_app.languages.ja.language_pack.lookup_ops.resolve_term",
            return_value=EntryResolution(
                [entry],
                "\u98df\u3079\u308b",
                "morphology-normalized",
            ),
        ):
            result = pack.dictionary_lookup(
                "\u98df\u3079\u305f",
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(
                requested_term="\u98df\u3079\u305f",
                suggestion=DictionarySuggestion(
                    "\u98df\u3079\u308b",
                    (entry,),
                    "morphology-normalized",
                ),
            ),
        )

    def test_dictionary_lookup_excludes_morphology_resolution_when_authoritative_only(
        self,
    ) -> None:
        pack = _pack()
        entry = {"expression": "\u98df\u3079\u308b"}

        with patch(
            "anki_builder_app.languages.ja.language_pack.lookup_ops.resolve_term",
            return_value=EntryResolution(
                [entry],
                "\u98df\u3079\u308b",
                "morphology-normalized",
            ),
        ):
            result = pack.dictionary_lookup(
                "\u98df\u3079\u305f",
                policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(requested_term="\u98df\u3079\u305f"),
        )

    def test_dictionary_lookup_keeps_curated_redirect_authoritative(self) -> None:
        pack = _pack()
        entry = {"expression": "\u660e\u65e5"}

        with patch(
            "anki_builder_app.languages.ja.language_pack.lookup_ops.resolve_term",
            return_value=EntryResolution([entry], "\u660e\u65e5"),
        ):
            result = pack.dictionary_lookup(
                "\u3042\u3057\u305f",
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertEqual(
            result,
            DictionaryLookupResult(
                requested_term="\u3042\u3057\u305f",
                match=DictionaryMatch(
                    "\u660e\u65e5",
                    (entry,),
                    "dictionary-redirect",
                ),
            ),
        )

    def test_dictionary_bundles_delegate_to_japanese_bundle_builder(self) -> None:
        pack = _pack()
        built_bundles = [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("cat",),
                example_text="\u732b\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002",
                pronunciation="\u306d\u3053",
                source_url="https://example.invalid/source",
                entries=(),
            )
        ]

        with patch(
            "anki_builder_app.languages.ja.language_pack.sense_bundles.build_sense_bundles",
            return_value=built_bundles,
        ) as build_sense_bundles:
            result = pack.dictionary_bundles(
                [{"expression": "\u732b"}],
                "\u732b",
                "\u732b",
                "\u306d\u3053",
                "\u732b",
                DictionarySeed(definitions=("fallback",), pronunciation="\u306d\u3053"),
            )

        self.assertIs(result, built_bundles)
        build_sense_bundles.assert_called_once_with(
            [{"expression": "\u732b"}],
            "\u732b",
            "\u732b",
            "\u306d\u3053",
            "\u732b",
        )

    def test_dictionary_bundles_create_japanese_fallback_bundle(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.ja.language_pack.sense_bundles.build_sense_bundles",
            return_value=[],
        ):
            result = pack.dictionary_bundles(
                [],
                "\u732b",
                "\u732b",
                "\u306d\u3053",
                "\u732b",
                DictionarySeed(
                    definitions=("cat",),
                    pronunciation="\u306d\u3053",
                    part_of_speech_label="Noun",
                ),
            )

        self.assertEqual(
            result,
            [
                DictionaryBundle(
                    part_of_speech_key="noun",
                    part_of_speech_label="Noun",
                    definitions=("cat",),
                    example_text="",
                    pronunciation="\u306d\u3053",
                    source_url="",
                    entries=(),
                )
            ],
        )

    def test_add_card_example_uses_japanese_example_operations(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.ja.language_pack.example_ops.find_best_example_candidate",
            return_value=ExampleCandidate(
                text="\u732b\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002",
                translation="The cat is sleeping.",
                source="ja-lexicon",
                flag="",
            ),
        ) as find_best:
            result = pack.add_card_example(
                term="\u732b",
                primary="\u732b",
                secondary="\u306d\u3053",
                pos_label="Noun",
                definitions=("cat",),
            )

        self.assertEqual(
            result,
            LanguageExample(
                text="\u732b\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002",
                source="ja-lexicon",
                flag="",
                translation="The cat is sleeping.",
            ),
        )
        find_best.assert_called_once_with(
            kaikki_source=pack.kaikki_source,
            term="\u732b",
            primary="\u732b",
            reading="\u306d\u3053",
            pos="Noun",
            definitions=("cat",),
        )

    def test_add_card_example_returns_none_when_no_japanese_example_exists(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.ja.language_pack.example_ops.find_best_example_candidate",
            return_value=None,
        ):
            result = pack.add_card_example(
                term="\u672a\u77e5",
                primary="\u672a\u77e5",
                secondary="\u307f\u3061",
                pos_label="Noun",
                definitions=("unknown",),
            )

        self.assertIsNone(result)

    def test_usage_notes_render_typed_sense_metadata(self) -> None:
        pack = _pack()
        bundles = [
            DictionaryBundle(
                part_of_speech_key="noun",
                part_of_speech_label="Noun",
                definitions=("cat",),
                example_text="",
                pronunciation="\u306d\u3053",
                source_url="",
                senses=(
                    DictionarySenseData(
                        "cat",
                        (),
                        (
                            "Usage: usually written using kana alone",
                            "Domain: animals & pets",
                        ),
                    ),
                ),
            )
        ]

        self.assertEqual(
            pack.usage_notes(bundles, "\u732b", "\u732b"),
            "Usage: usually written using kana alone<br>"
            "Domain: animals &amp; pets",
        )

    def test_generated_word_audio_input_uses_primary_and_reading(self) -> None:
        pack = _pack()

        prepared = pack.generated_word_audio_input(
            primary="\u732b",
            term="term",
            pronunciation="\u306d\u3053",
        )

        self.assertEqual(prepared.term_text, "\u732b")
        self.assertEqual(prepared.pronunciation_hint, "\u306d\u3053")

    def test_generated_sentence_audio_input_strips_ruby_html(self) -> None:
        pack = _pack()

        prepared = pack.generated_sentence_audio_input(
            example_html="<ruby>\u732b<rt>\u306d\u3053</rt></ruby>\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002",
            primary="\u732b",
            term="term",
            pronunciation="\u306d\u3053",
        )

        self.assertEqual(prepared.sentence_text, "\u732b\u304c\u5bdd\u3066\u3044\u307e\u3059\u3002")
        self.assertEqual(prepared.term_text, "\u732b")
        self.assertEqual(prepared.pronunciation_hint, "\u306d\u3053")

    def test_translation_pronunciation_audio_input_preserves_sentence_for_prosody(self) -> None:
        pack = _pack()

        with patch("anki_builder_app.languages.ja.language_pack.morphology.reading_for_text", return_value="\u305b\u3093\u305b\u3044"):
            prepared = pack.translation_pronunciation_audio_input("\u5148\u751f\u3002")

        self.assertEqual(prepared.sentence_text, "\u5148\u751f\u3002")
        self.assertEqual(prepared.term_text, "\u5148\u751f\u3002")
        self.assertEqual(prepared.pronunciation_hint, "\u305b\u3093\u305b\u3044")

    def test_translation_pronunciation_audio_input_preserves_kana_without_morphology(self) -> None:
        pack = _pack()

        with patch(
            "anki_builder_app.languages.ja.language_pack.morphology.reading_for_text",
            side_effect=AssertionError("kana text should not require morphology"),
        ):
            prepared = pack.translation_pronunciation_audio_input("  \u306d\u3053  ")

        self.assertEqual(prepared.sentence_text, "\u306d\u3053")
        self.assertEqual(prepared.term_text, "\u306d\u3053")
        self.assertEqual(prepared.pronunciation_hint, "\u306d\u3053")


if __name__ == "__main__":
    unittest.main()
