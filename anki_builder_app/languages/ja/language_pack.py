"""Japanese language pack for the current profile-scoped card workflow."""

from __future__ import annotations

import html
from dataclasses import dataclass

from anki_builder_app.languages.ja.analysis import morphology
from anki_builder_app.languages.ja.analysis.text import is_kana, unique
from anki_builder_app.languages.ja.operations import examples as example_ops
from anki_builder_app.languages.ja.operations import lookup as lookup_ops
from anki_builder_app.languages.ja.operations import sense_bundles
from anki_builder_app.languages.ja.rendering import note_fields
from anki_builder_app.languages.ja.sources import local_lexicon
from anki_builder_app.languages.ja.sources.entry_access import (
    entry_alt_forms,
    entry_kana,
    entry_word,
)
from anki_builder_app.languages.ja.sources.kaikki import JapaneseKaikkiSource
from anki_builder_app.languages.ja.sources.jmdict import JapaneseJmDictSource
from anki_builder_app.languages.packs import (
    DictionaryBundle,
    DictionaryForms,
    DictionaryLookupPolicy,
    DictionaryLookupResult,
    DictionaryMatch,
    DictionarySeed,
    DictionarySuggestion,
    GeneratedWordAudioInput,
    LanguageExample,
    LanguagePack,
    PreparedSentenceAudioInput,
    WordAudioInput,
)


@dataclass(frozen=True)
class JapaneseLanguagePack(LanguagePack):
    """Japanese-specific lookup, rendering, and TTS input behavior."""

    kaikki_source: JapaneseKaikkiSource
    jmdict_source: JapaneseJmDictSource
    pack_id: str = "japanese"

    def tatoeba_language_code(self) -> str:
        """Return Tatoeba's Japanese language code."""

        return "jpn"

    def lookup_terms(self, word: str) -> list[str]:
        """Return raw, dictionary, and local alternate Japanese lookup terms."""

        cleaned = word.strip()
        values = [cleaned, *morphology.dictionary_lookup_candidates(cleaned)]
        entry = local_lexicon.local_entry_for(cleaned)
        if entry:
            values.extend(
                [
                    str(entry.get("expression") or ""),
                    str(entry.get("kana") or ""),
                    *(str(value) for value in entry.get("alt_forms", [])),
                ]
            )
        return unique(values)

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        """Return exact matches and policy-controlled morphology suggestions."""

        resolution = lookup_ops.resolve_term(
            term,
            self.kaikki_source,
            self.jmdict_source,
        )
        if not resolution.entries:
            return DictionaryLookupResult(requested_term=term)
        if resolution.suggestion_reason is not None:
            suggestion = (
                DictionarySuggestion(
                    matched_term=resolution.matched_term,
                    entries=tuple(resolution.entries),
                    reason=resolution.suggestion_reason,
                )
                if policy is DictionaryLookupPolicy.INCLUDE_SUGGESTIONS
                else None
            )
            return DictionaryLookupResult(
                requested_term=term,
                suggestion=suggestion,
            )
        match = DictionaryMatch(
            matched_term=resolution.matched_term,
            entries=tuple(resolution.entries),
            kind=(
                "exact"
                if resolution.matched_term == term.strip()
                else "dictionary-redirect"
            ),
        )
        return DictionaryLookupResult(requested_term=term, match=match)

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        """Return expression, kana, and alternate written forms."""

        if entry_rows:
            entry = entry_rows[0]
            primary = entry_word(entry) or matched_term or term.strip()
            secondary = entry_kana(entry) or _kana_fallback(term, primary)
            alternates = entry_alt_forms(entry, primary, secondary)
            return DictionaryForms(primary, secondary, tuple(alternates))
        cleaned = term.strip()
        secondary = cleaned if is_kana(cleaned) else morphology.reading_for_text(cleaned)
        return DictionaryForms(cleaned, secondary)

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        """Return best-effort Japanese reading and optional local definitions."""

        entry = local_lexicon.local_entry_for(primary or term)
        definitions = tuple(str(value) for value in entry.get("definitions", []) if value) if entry else ()
        pronunciation = secondary or (str(entry.get("kana") or "") if entry else "")
        pronunciation = pronunciation or morphology.reading_for_text(primary or term)
        pos_label = part_of_speech_label or (str(entry.get("pos") or "") if entry else "")
        pos_label = pos_label or morphology.pos_label_for_text(primary or term)
        return DictionarySeed(
            definitions=definitions,
            pronunciation=pronunciation,
            part_of_speech_label=pos_label,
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
        """Return one generated-card bundle per Japanese dictionary sense group."""

        bundles = sense_bundles.build_sense_bundles(
            entry_rows,
            term,
            primary,
            secondary,
            matched_term,
        )
        if bundles:
            return bundles
        return [
            sense_bundles.fallback_bundle(
                list(seed.definitions),
                seed.pronunciation,
                primary,
                term,
                seed.part_of_speech_label,
            )
        ]

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        """Return the human-readable JMdict/Jisho source URL."""

        return self.jmdict_source.source_url(matched_term) if has_entries and matched_term else ""

    def usage_notes(self, bundles: list[DictionaryBundle], primary: str, term: str) -> str:
        """Return template-ready usage notes for Japanese cards."""

        del primary, term
        notes = unique(
            note
            for bundle in bundles
            for sense in bundle.senses
            for note in sense.usage_notes
        )
        return "<br>".join(html.escape(note) for note in notes)

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        """Return useful Japanese alternate written forms."""

        return local_lexicon.useful_alt_forms(term, primary, secondary)

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        """Keep generated kana as note metadata, not canonical redirect evidence."""

        del term, primary, secondary, alternate_forms
        return []

    def canonical_lookup_term(self, term: str) -> str:
        """Return the first normalized dictionary lookup candidate."""

        candidates = morphology.dictionary_lookup_candidates(term)
        return candidates[0] if candidates else term.strip()

    def secondary_form(self, term: str) -> str:
        """Return the kana reading for a Japanese term when available."""

        cleaned = term.strip()
        return cleaned if is_kana(cleaned) else morphology.reading_for_text(cleaned)

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        """Return a display/audio kana reading."""

        return pronunciation.strip() or self.secondary_form(primary)

    def character_breakdown(self, primary: str, secondary: str) -> str:
        """Return compact kana notes for Japanese vocabulary cards."""

        return note_fields.char_breakdown(primary, secondary)

    def example_lookup_terms(self, primary: str, secondary: str, term: str) -> list[str]:
        """Return de-duplicated Japanese terms used for example sentence search."""

        canonical = self.canonical_lookup_term(primary or term)
        return unique([term, primary, secondary, canonical])

    def add_card_example(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
    ) -> LanguageExample | None:
        """Return a Japanese dictionary-backed example for generated cards."""

        candidate = example_ops.find_best_example_candidate(
            kaikki_source=self.kaikki_source,
            term=term,
            primary=primary,
            reading=secondary,
            pos=pos_label,
            definitions=definitions,
        )
        if candidate is None or not candidate.text:
            return None
        return LanguageExample(
            text=candidate.text,
            source=candidate.source,
            flag=candidate.flag,
            translation=candidate.translation,
        )

    def format_example_html(self, example_text: str, primary: str, secondary: str) -> str:
        """Return escaped Japanese example HTML with ruby and term highlighting."""

        return note_fields.bold_term_in_example(example_text, primary, secondary)

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        """Return Japanese word-audio input for a generated candidate."""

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
        """Return Japanese sentence-audio input for a generated candidate."""

        return PreparedSentenceAudioInput(
            sentence_text=note_fields.raw_sentence_for_audio(example_html),
            term_text=primary or term,
            pronunciation_hint=pronunciation,
        )

    def translation_pronunciation_audio_input(
        self,
        text: str,
    ) -> PreparedSentenceAudioInput:
        """Return Japanese sentence-audio input for translated message pronunciation."""

        cleaned = text.strip()
        reading = self.normalize_pronunciation("", cleaned) or cleaned
        return PreparedSentenceAudioInput(
            sentence_text=cleaned,
            term_text=cleaned,
            pronunciation_hint=reading,
        )

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        """Return Japanese word-audio TTS input and Kana field updates."""

        cleaned = pronunciation_text.strip()
        updates = {"Kana": cleaned} if cleaned and is_kana(cleaned) else {}
        return WordAudioInput(
            display_pronunciation=cleaned,
            tts_input=cleaned,
            anki_field_updates=updates,
        )

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        """Return Japanese sentence TTS input for edit overrides."""

        return pronunciation_text.strip()


def _kana_fallback(term: str, primary: str) -> str:
    cleaned = term.strip()
    if is_kana(cleaned):
        return cleaned
    return morphology.reading_for_text(primary or cleaned)
