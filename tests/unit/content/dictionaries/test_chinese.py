"""Regression tests adapted from the legacy alt-forms diagnostic script."""

from __future__ import annotations

import importlib.util
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.dictionaries import chinese
from anki_builder_app.languages import (
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
)

TERM_ALT_TRAD = "\u6070\u9808"
TERM_ALT_SIMP = "\u6070\u987b"
TERM_CANONICAL = "\u5047\u4f7f"


def _cedict_source() -> Mock:
    source = Mock()
    source.load.return_value = {}
    source.best.return_value = ([], "")
    source.real_glosses.return_value = []
    source.char_variants.return_value = set()
    source.lookup.return_value = ([], "")
    return source


def _unihan_source() -> Mock:
    source = Mock()
    source.load.return_value = {}
    source.char_variants.return_value = set()
    source.is_strict_glyph_variant.return_value = False
    return source


def _jiashi_entry() -> dict:
    return {
        "lang_code": "zh",
        "word": TERM_CANONICAL,
        "pos": "conj",
        "forms": [
            {
                "form": TERM_ALT_TRAD,
                "tags": ["alternative", "Traditional-Chinese", "Hokkien"],
            },
            {
                "form": TERM_ALT_SIMP,
                "tags": ["alternative", "Simplified-Chinese", "Hokkien"],
            },
        ],
        "sounds": [
            {
                "zh_pron": "jia3 shi3",
                "tags": ["Mandarin", "Pinyin"],
            }
        ],
        "senses": [
            {
                "glosses": ["if; supposing; in the event that"],
            }
        ],
    }


def _mock_fetch_entries(term: str) -> list[dict]:
    if term == TERM_CANONICAL:
        return [_jiashi_entry()]
    return []


@unittest.skipIf(importlib.util.find_spec("opencc") is None, "opencc package is not installed")
class AltFormsDiagnosticTests(unittest.TestCase):
    """Verify the refactored lookup behavior for Kaikki alternative forms."""

    def test_canonical_entry_contains_hokkien_alt_forms(self) -> None:
        source = Mock()
        source.fetch_entries.side_effect = _mock_fetch_entries
        lookup = chinese.resolve_entries(
            TERM_CANONICAL,
            source,
            policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
        )
        self.assertIsNotNone(lookup.match)
        entries = list(lookup.match.entries)
        matched_term = lookup.match.matched_term
        trad, simp, kaikki_alt = chinese.extract_scripts(
            TERM_CANONICAL,
            entries,
            _cedict_source(),
            matched_term,
        )

        self.assertEqual(matched_term, TERM_CANONICAL)
        self.assertEqual(trad, TERM_CANONICAL)
        self.assertEqual(simp, "")
        self.assertEqual(entries[0]["forms"][0]["form"], TERM_ALT_TRAD)
        self.assertEqual(entries[0]["forms"][1]["form"], TERM_ALT_SIMP)
        self.assertEqual(kaikki_alt, [])

    def test_current_resolver_does_not_reverse_lookup_alt_forms(self) -> None:
        source = Mock()
        source.fetch_entries.side_effect = _mock_fetch_entries
        lookup = chinese.resolve_entries(
            TERM_ALT_TRAD,
            source,
            policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
        )
        entries = list(lookup.match.entries) if lookup.match else []
        matched_term = lookup.match.matched_term if lookup.match else TERM_ALT_TRAD
        trad, simp, kaikki_alt = chinese.extract_scripts(
            TERM_ALT_TRAD,
            entries,
            _cedict_source(),
            matched_term,
        )

        self.assertEqual(entries, [])
        self.assertEqual(matched_term, TERM_ALT_TRAD)
        self.assertEqual(trad, TERM_ALT_TRAD)
        self.assertEqual(simp, TERM_ALT_SIMP)
        self.assertEqual(kaikki_alt, [])

    def test_useful_alt_forms_includes_kaikki_forms_from_canonical_entry(self) -> None:
        source = Mock()
        source.fetch_entries.side_effect = _mock_fetch_entries
        with (
            patch("anki_builder_app.content.dictionaries.chinese.find_word_variants", return_value=[]),
        ):
            forms = chinese.useful_alt_forms(
                TERM_CANONICAL,
                TERM_CANONICAL,
                "",
                source,
                _cedict_source(),
                _unihan_source(),
            )

        self.assertEqual(forms, [TERM_ALT_TRAD, TERM_ALT_SIMP])

    def test_resolve_entries_follows_extra_forms_to_informative_entry(self) -> None:
        redirect_entry = {
            "lang_code": "zh",
            "redirectish": True,
            "forms": [{"form": "canonical"}],
            "redirects": ["redirected"],
        }
        informative_entry = {"lang_code": "zh", "senses": [{"glosses": ["definition"]}]}

        def fetch(term: str) -> list[dict]:
            return {
                "input": [redirect_entry, {"lang_code": "en"}],
                "canonical": [informative_entry],
            }.get(term, [])

        source = Mock()
        source.fetch_entries.side_effect = fetch

        with (
            patch.object(chinese.entries, "authoritative_lookup_candidates", return_value=[("input", "exact")]),
            patch.object(chinese.entries, "sort_entries", side_effect=lambda rows: rows),
            patch.object(chinese.entries, "entry_is_redirectish", side_effect=lambda entry: entry.get("redirectish", False)),
            patch.object(chinese.entries, "entry_score", return_value=1),
        ):
            lookup = chinese.resolve_entries(
                "input",
                source,
                policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
            )
            self.assertIsNotNone(lookup.match)
            rows = list(lookup.match.entries)
            matched_term = lookup.match.matched_term

        self.assertEqual(rows, [informative_entry])
        self.assertEqual(matched_term, "canonical")

    def test_resolve_entries_returns_best_redirect_fallback_when_no_informative_entry_exists(self) -> None:
        first_entry = {"lang_code": "zh", "redirectish": True, "redirects": "extra"}
        better_entry = {"lang_code": "zh", "redirectish": True}

        def fetch(term: str) -> list[dict]:
            return {"input": [first_entry], "extra": [better_entry]}.get(term, [])

        def score(entry: dict) -> int:
            return 5 if entry is better_entry else 1

        source = Mock()
        source.fetch_entries.side_effect = fetch

        with (
            patch.object(chinese.entries, "authoritative_lookup_candidates", return_value=[("input", "exact")]),
            patch.object(chinese.entries, "sort_entries", side_effect=lambda rows: rows),
            patch.object(chinese.entries, "entry_is_redirectish", return_value=True),
            patch.object(chinese.entries, "entry_score", side_effect=score),
        ):
            lookup = chinese.resolve_entries(
                "input",
                source,
                policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
            )
            self.assertIsNotNone(lookup.match)
            rows = list(lookup.match.entries)
            matched_term = lookup.match.matched_term

        self.assertEqual(rows, [better_entry])
        self.assertEqual(matched_term, "extra")

    def test_spaced_xiehouyu_requires_confirmation_but_exact_dash_is_authoritative(self) -> None:
        requested = "\u738b\u516b\u770b\u7da0\u8c46 \u5c0d\u4e0a\u773c\u4e86"
        canonical = "\u738b\u516b\u770b\u7da0\u8c46\u2014\u2014\u5c0d\u4e0a\u773c\u4e86"
        informative = {"lang_code": "zh", "senses": [{"glosses": ["definition"]}]}
        source = Mock()
        source.fetch_entries.side_effect = lambda term: [informative] if term == canonical else []

        with (
            patch.object(chinese.cc_s2t, "convert", side_effect=lambda value: value),
            patch.object(chinese.cc_t2s, "convert", side_effect=lambda value: value),
        ):
            suggested = chinese.resolve_entries(
                requested,
                source,
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )
            strict = chinese.resolve_entries(
                requested,
                source,
                policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
            )
            exact = chinese.resolve_entries(
                canonical,
                source,
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertIsNone(suggested.match)
        self.assertIsNotNone(suggested.suggestion)
        self.assertEqual(suggested.suggestion.matched_term, canonical)
        self.assertEqual(suggested.suggestion.reason, "xiehouyu-separator")
        self.assertIsNone(strict.match)
        self.assertIsNone(strict.suggestion)
        self.assertIsNotNone(exact.match)
        self.assertEqual(exact.match.matched_term, canonical)
        self.assertEqual(exact.match.kind, "exact")

    def test_ambiguous_heuristic_matches_do_not_produce_a_suggestion(self) -> None:
        informative = {"lang_code": "zh", "senses": [{"glosses": ["definition"]}]}
        source = Mock()
        source.fetch_entries.side_effect = (
            lambda term: [informative] if term in {"AB", "A\u2014\u2014B"} else []
        )

        with (
            patch.object(chinese.cc_s2t, "convert", side_effect=lambda value: value),
            patch.object(chinese.cc_t2s, "convert", side_effect=lambda value: value),
        ):
            lookup = chinese.resolve_entries(
                "A B",
                source,
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertIsNone(lookup.match)
        self.assertIsNone(lookup.suggestion)

    def test_existing_normalizations_are_suggestions_not_matches(self) -> None:
        informative = {"lang_code": "zh", "senses": [{"glosses": ["definition"]}]}
        cases = (
            ("A B", "AB", "space-removed"),
            ("term\u3002", "term", "terminal-punctuation-removed"),
            ("left\uff0cright", "left,right", "comma-width-changed"),
        )

        for requested, canonical, reason in cases:
            with self.subTest(requested=requested):
                source = Mock()
                source.fetch_entries.side_effect = (
                    lambda term, canonical=canonical: [informative] if term == canonical else []
                )
                with (
                    patch.object(chinese.cc_s2t, "convert", side_effect=lambda value: value),
                    patch.object(chinese.cc_t2s, "convert", side_effect=lambda value: value),
                ):
                    suggested = chinese.resolve_entries(
                        requested,
                        source,
                        policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
                    )
                    strict = chinese.resolve_entries(
                        requested,
                        source,
                        policy=DictionaryLookupPolicy.AUTHORITATIVE_ONLY,
                    )

                self.assertIsNone(suggested.match)
                self.assertIsNotNone(suggested.suggestion)
                self.assertEqual(suggested.suggestion.matched_term, canonical)
                self.assertEqual(suggested.suggestion.reason, reason)
                self.assertIsNone(strict.match)
                self.assertIsNone(strict.suggestion)

    def test_script_equivalent_dictionary_form_is_authoritative(self) -> None:
        simplified = "\u738b\u516b\u770b\u7eff\u8c46"
        traditional = "\u738b\u516b\u770b\u7da0\u8c46"
        informative = {"lang_code": "zh", "senses": [{"glosses": ["definition"]}]}
        source = Mock()
        source.fetch_entries.side_effect = lambda term: [informative] if term == traditional else []

        with (
            patch.object(
                chinese.cc_s2t,
                "convert",
                side_effect=lambda value: traditional if value == simplified else value,
            ),
            patch.object(
                chinese.cc_t2s,
                "convert",
                side_effect=lambda value: simplified if value == traditional else value,
            ),
        ):
            lookup = chinese.resolve_entries(
                simplified,
                source,
                policy=DictionaryLookupPolicy.INCLUDE_SUGGESTIONS,
            )

        self.assertIsNotNone(lookup.match)
        self.assertEqual(lookup.match.matched_term, traditional)
        self.assertEqual(lookup.match.kind, "script-variant")
        self.assertIsNone(lookup.suggestion)

    def test_extract_scripts_accepts_canonical_forms_and_cedict_override(self) -> None:
        entry_rows = [
            {
                "forms": [
                    {"form": "", "tags": ["Traditional-Chinese"]},
                    {"form": "ignored", "tags": ["dialect"]},
                    {"form": "WrongTrad", "tags": ["Traditional-Chinese"]},
                    {"form": "TradA", "tags": ["Traditional-Chinese"]},
                    {"form": "TradB", "tags": ["Traditional-Chinese"]},
                    {"form": "SimpForm", "tags": ["Simplified-Chinese"]},
                ]
            }
        ]
        simp_map = {
            "TradA": "simp",
            "TradB": "simp",
            "WrongTrad": "other",
            "SimpForm": "simp",
            "term": "other-term",
            "CedictTrad": "simp",
        }

        cedict_source = _cedict_source()
        cedict_source.load.return_value = {"SimpForm": [{"trad": "CedictTrad"}]}
        with (
            patch.object(chinese.cc_s2t, "convert", side_effect=lambda value: "TradA" if value == "base" else value),
            patch.object(chinese.cc_t2s, "convert", side_effect=lambda value: simp_map.get(value, value)),
        ):
            trad, simp, alt_trad = chinese.extract_scripts(
                "term",
                entry_rows,
                cedict_source,
                matched_term="base",
            )

        self.assertEqual(trad, "CedictTrad")
        self.assertEqual(simp, "SimpForm")
        self.assertEqual(alt_trad, ["TradB"])

    def test_pinyin_normalization_uses_generated_pinyin_when_needed(self) -> None:
        with patch.object(chinese.chinese_pinyin, "joined_lazy_tone_pinyin", return_value="generated"):
            self.assertEqual(chinese.normalize_pinyin("", "\u8a8d\u540c"), "generated")
            self.assertEqual(chinese.normalize_pinyin("ren4 tong2", "\u8a8d\u540c"), "generated")
            self.assertEqual(chinese.normalize_pinyin("r\u00e9n t\u00f3ng", "\u8a8d\u540c"), "r\u00e9n t\u00f3ng")

        self.assertTrue(chinese.has_tone_numbers("ren4 tong2"))
        self.assertFalse(chinese.has_tone_numbers("r\u00e9n t\u00f3ng"))

    def test_find_word_variants_filters_by_records_and_gloss_overlap(self) -> None:
        cedict_index = {
            "\u8fad": [{"glosses": ["word"]}],
            "\u932f": [{"glosses": ["wrong"]}],
        }

        def real_glosses(term: str) -> list[str]:
            return {
                "\u8a5e": ["word"],
                "\u8fad": ["word"],
                "\u932f": ["wrong"],
            }.get(term, [])

        cedict_source = _cedict_source()
        cedict_source.load.return_value = cedict_index
        cedict_source.real_glosses.side_effect = real_glosses
        unihan_source = _unihan_source()
        unihan_source.is_strict_glyph_variant.side_effect = lambda _ch, variant: variant == "\u8fad"
        with (
            patch.object(chinese, "_all_char_variants", return_value={"\u8fad", "\u932f", "\u7121"}),
        ):
            variants = chinese.find_word_variants("\u8a5e", cedict_source, unihan_source)

        self.assertEqual(variants, [{"form": "\u8fad", "relation": "duplicate"}])

    def test_find_word_variants_uses_unihan_relations_when_cedict_candidate_is_missing(self) -> None:
        cedict_source = _cedict_source()
        cedict_source.load.return_value = {"\u8a5e": [{"glosses": ["word"]}]}
        unihan_source = _unihan_source()
        unihan_source.load.return_value = {"\u8a5e": {"kSemanticVariant": ["\u8fad"]}}
        with (
            patch.object(chinese, "_all_char_variants", return_value={"\u8fad"}),
        ):
            variants = chinese.find_word_variants("\u8a5e", cedict_source, unihan_source)

        self.assertEqual(variants, [{"form": "\u8fad", "relation": "related"}])

    def test_best_cedict_delegates_to_explicit_source(self) -> None:
        source = _cedict_source()
        source.best.return_value = (["definition"], "pin1")

        self.assertEqual(chinese.best_cedict("trad", "simp", "term", source), (["definition"], "pin1"))
        source.best.assert_called_once_with("trad", "simp", "term")

    def test_kaikki_alternative_forms_filters_language_tags_and_duplicates(self) -> None:
        source = Mock()
        source.fetch_entries.return_value = [
                {"lang_code": "en", "forms": [{"form": "ignored", "tags": ["alternative", "Traditional-Chinese"]}]},
                {
                    "lang_code": "zh",
                    "forms": [
                        {"form": "\u8a8d\u540c", "tags": ["alternative", "Traditional-Chinese"]},
                        {"form": "\u8a8d\u53ef", "tags": ["alternative", "Traditional-Chinese"]},
                        {"form": "\u8a8d\u53ef", "tags": ["alternative", "Traditional-Chinese"]},
                        {"form": "\u8ba4\u53ef", "tags": ["Simplified-Chinese"]},
                    ],
                },
            ]
        forms = chinese.kaikki_alternative_forms("\u8a8d\u540c", "\u8a8d\u540c", "\u8ba4\u540c", source)

        self.assertEqual(forms, ["\u8a8d\u53ef"])

    def test_useful_alt_forms_combines_variant_and_kaikki_forms_without_repeating_shown_forms(self) -> None:
        source = Mock()
        with (
            patch.object(
                chinese,
                "find_word_variants",
                return_value=[
                    {"form": "\u8a8d\u540c", "relation": "duplicate"},
                    {"form": "\u8ba4\u540c", "relation": "duplicate"},
                    {"form": "\u8a8d\u53ef", "relation": "related"},
                ],
            ),
            patch.object(chinese, "kaikki_alternative_forms", return_value=["\u8a8d\u53ef", "\u540c\u610f"]),
        ):
            forms = chinese.useful_alt_forms(
                "\u8a8d\u540c",
                "\u8a8d\u540c",
                "\u8ba4\u540c",
                source,
                _cedict_source(),
                _unihan_source(),
            )

        self.assertEqual(forms, ["\u8a8d\u53ef", "\u540c\u610f"])

    def test_char_breakdown_formats_han_character_glosses(self) -> None:
        source = Mock()
        cedict_source = _cedict_source()
        with patch.object(chinese, "_char_gloss", side_effect=lambda char, _source, _cedict: {"\u8a8d": "recognize", "\u540c": "same"}.get(char, "")):
            self.assertEqual(
                chinese.char_breakdown("\u8a8d\u540c", "\u8ba4\u540c", source, cedict_source),
                "\u8a8d: recognize<br>\u540c: same",
            )

        with patch.object(chinese, "_char_gloss", return_value=""):
            self.assertEqual(chinese.char_breakdown("abc", "", source, cedict_source), "")

    def test_char_gloss_prefers_non_redirect_dictionary_definitions_then_cedict(self) -> None:
        source = Mock()
        cedict_source = _cedict_source()
        with (
            patch.object(
                chinese,
                "resolve_entries",
                return_value=DictionaryLookupResult(
                    requested_term="\u8a8d",
                    match=DictionaryMatch(
                        "\u8a8d",
                        (
                        {
                            "senses": [
                                {"glosses": ["variant of something"]},
                                {"glosses": ["recognize ; approve"]},
                            ]
                        },
                        ),
                        "exact",
                    ),
                ),
            ),
        ):
            self.assertEqual(chinese._char_gloss("\u8a8d", source, cedict_source), "recognize")

        cedict_source.lookup.side_effect = [(["surname Ren", "approve ; recognize"], ""), ([], "")]
        with (
            patch.object(
                chinese,
                "resolve_entries",
                return_value=DictionaryLookupResult(requested_term="\u8a8d"),
            ),
        ):
            self.assertEqual(chinese._char_gloss("\u8a8d", source, cedict_source), "approve")


if __name__ == "__main__":
    unittest.main()
