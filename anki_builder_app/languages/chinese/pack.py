"""Chinese language pack implementation."""

from __future__ import annotations

import html
from dataclasses import dataclass

from anki_builder_app.deck_content.bundles import build_bundles
from anki_builder_app.content.dictionaries.chinese import (
    best_cedict,
    char_breakdown,
    extract_scripts,
    normalize_pinyin,
    resolve_entries,
    useful_alt_forms,
)
from anki_builder_app.content.dictionaries.entries import (
    extract_usage_notes,
    mandarin_pronunciation_option,
)
from anki_builder_app.content.dictionaries.cedict import CedictSource
from anki_builder_app.content.dictionaries.kaikki import ChineseKaikkiSource
from anki_builder_app.content.dictionaries.unihan import UnihanSource
from anki_builder_app.content.dictionaries.wiktionary import WiktionaryUsageNoteSource
from anki_builder_app.languages.packs import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionarySenseData,
    DictionarySeed,
    GeneratedWordAudioInput,
    LanguagePack,
    PreparedSentenceAudioInput,
    WordAudioInput,
)

from . import pinyin as chinese_pinyin
from . import text as chinese_text
from . import tones as chinese_tones
from .formatting import bold_term_in_example
from .script import lookup_variants, to_simplified, to_traditional


def _sentence_audio_term_for_example(sentence_text: str, primary: str, term: str) -> str:
    """Choose the target form that best matches the visible example text."""

    candidates = tuple(dict.fromkeys(value for value in (primary, term) if value))
    for candidate in candidates:
        if candidate in sentence_text:
            return candidate

    simplified_sentence = to_simplified(sentence_text)
    for candidate in candidates:
        if to_simplified(candidate) in simplified_sentence:
            return candidate
    return primary or term


@dataclass(frozen=True)
class ChineseLanguagePack(LanguagePack):
    """Current Chinese-specific language behavior."""

    kaikki_source: ChineseKaikkiSource
    cedict_source: CedictSource
    unihan_source: UnihanSource
    wiktionary_source: WiktionaryUsageNoteSource
    pack_id: str = "chinese"

    def tatoeba_language_code(self) -> str:
        """Return Tatoeba's Mandarin language code."""

        return "cmn"

    def lookup_terms(self, word: str) -> list[str]:
        """Return input, traditional, and simplified lookup terms."""

        return lookup_variants(word)

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        """Return an authoritative match and, when allowed, a suggestion."""

        return resolve_entries(term, self.kaikki_source, policy=policy)

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        """Return traditional, simplified, and alternate traditional forms."""

        primary, secondary, alternates = extract_scripts(
            term,
            entry_rows,
            self.cedict_source,
            matched_term,
        )
        return DictionaryForms(primary, secondary, tuple(alternates))

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        """Return merged CC-CEDICT definitions and pinyin as seed data."""

        definitions, pronunciation = best_cedict(primary, secondary, term, self.cedict_source)
        return DictionarySeed(
            definitions=tuple(definitions),
            pronunciation=pronunciation,
            part_of_speech_label=part_of_speech_label,
        )

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        """Return Chinese dictionary bundles, using CEDICT seed data if needed."""

        bundles = build_bundles(entry_rows, term, primary, secondary, matched_term)
        if bundles:
            return bundles
        pronunciation = self.normalize_pronunciation(
            seed.pronunciation or "",
            primary or term,
        )
        pronunciation_options = (
            (mandarin_pronunciation_option(pronunciation),)
            if pronunciation
            else ()
        )
        return [
            DictionaryBundle(
                part_of_speech_key="",
                part_of_speech_label=seed.part_of_speech_label,
                definitions=seed.definitions,
                example_text="",
                pronunciation=pronunciation,
                source_url="",
                senses=tuple(
                    DictionarySenseData(definition, pronunciation_options)
                    for definition in seed.definitions
                ),
                pronunciation_options=pronunciation_options,
                entries=(),
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        """Return the Kaikki source URL for Chinese Wiktionary-backed entries."""

        return self.kaikki_source.html_url(matched_term) if has_entries else ""

    def usage_notes(self, bundles: list[DictionaryBundle], primary: str, term: str) -> str:
        """Return Chinese usage notes from dictionary entries or Wiktionary."""

        all_entries = [entry for bundle in bundles for entry in bundle.entries]
        usage_notes = extract_usage_notes(all_entries)
        if not usage_notes:
            raw_notes = self.wiktionary_source.fetch_usage_notes(primary or term)
            if raw_notes:
                usage_notes = html.escape(raw_notes)
        return usage_notes

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        """Return useful alternate Chinese written forms."""

        return useful_alt_forms(
            term,
            primary,
            secondary,
            self.kaikki_source,
            self.cedict_source,
            self.unihan_source,
        )

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        """Treat resolved Chinese script variants as canonical lookup targets."""

        del term, primary, secondary
        return list(alternate_forms)

    def canonical_lookup_term(self, term: str) -> str:
        """Return normalized traditional form for lookup retries."""

        return to_traditional(to_simplified(term))

    def secondary_form(self, term: str) -> str:
        """Return simplified Chinese for a term."""

        return to_simplified(term)

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        """Return normalized pinyin for display and TTS alignment."""

        return normalize_pinyin(pronunciation, primary)

    def character_breakdown(self, primary: str, secondary: str) -> str:
        """Return HTML character breakdown for Chinese vocabulary cards."""

        return char_breakdown(primary, secondary, self.kaikki_source, self.cedict_source)

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        """Return Chinese word-audio TTS input and related field updates."""

        display_pronunciation = chinese_pinyin.tone_numbers_to_marks(pronunciation_text)
        tts_input = chinese_tones.tone_number_input_to_tts_input(pronunciation_text)
        tts_input = tts_input or chinese_tones.edit_audio_input_to_tts_input(pronunciation_text)
        if not tts_input:
            tts_input = chinese_pinyin.syllables_to_uppercase_nospace(
                chinese_pinyin.split_pinyin(display_pronunciation)
            )
        return WordAudioInput(
            display_pronunciation=display_pronunciation,
            tts_input=tts_input,
            anki_field_updates=chinese_tones.pinyin_update_for_audio_input(pronunciation_text),
        )

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        """Return permissive Chinese sentence TTS input."""

        return chinese_tones.sentence_pronunciation_to_tts_input(pronunciation_text)

    def example_lookup_terms(self, primary: str, secondary: str, term: str) -> list[str]:
        """Return traditional/simplified forms for corpus and example lookup."""

        canonical_trad = to_traditional(primary or term)
        canonical_simp = to_simplified(canonical_trad)
        return list(
            dict.fromkeys(
                value
                for value in [term, primary, secondary, canonical_trad, canonical_simp]
                if value
            )
        )

    def format_example_html(self, example_text: str, primary: str, secondary: str) -> str:
        """Return escaped Chinese example HTML with the target term highlighted."""

        return bold_term_in_example(
            html.escape(example_text),
            html.escape(primary),
            html.escape(secondary),
        )

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        """Return Chinese word-audio input for a generated candidate."""

        return GeneratedWordAudioInput(
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> PreparedSentenceAudioInput:
        """Return Chinese sentence-audio input for a generated candidate."""

        sentence_text = chinese_text.strip_html_for_tts(example_html)
        return PreparedSentenceAudioInput(
            sentence_text=sentence_text,
            term_text=_sentence_audio_term_for_example(sentence_text, primary, term),
            pronunciation_hint=pronunciation,
        )

    def translation_pronunciation_audio_input(
        self,
        text: str,
    ) -> PreparedSentenceAudioInput:
        """Return Chinese audio input for translated message pronunciation."""

        return PreparedSentenceAudioInput(
            sentence_text=text,
            term_text="",
            pronunciation_hint="",
        )
