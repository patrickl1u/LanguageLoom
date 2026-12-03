"""Language pack abstractions for profile-selected language behavior."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, Mapping


PronunciationProvenanceCategory = Literal["register", "spelling", "usage"]
DictionaryMatchKind = Literal["exact", "script-variant", "dictionary-redirect"]
DictionarySuggestionReason = Literal[
    "space-removed",
    "terminal-punctuation-removed",
    "comma-width-changed",
    "xiehouyu-separator",
    "morphology-normalized",
]


class DictionaryLookupPolicy(str, Enum):
    """Control whether a dictionary lookup may return heuristic suggestions."""

    INCLUDE_SUGGESTIONS = "include-suggestions"
    AUTHORITATIVE_ONLY = "authoritative-only"


@dataclass(frozen=True)
class DictionaryMatch:
    """An authoritative dictionary match safe to use without confirmation."""

    matched_term: str
    entries: tuple[dict[str, Any], ...]
    kind: DictionaryMatchKind


@dataclass(frozen=True)
class DictionarySuggestion:
    """A plausible non-exact dictionary match requiring user confirmation."""

    matched_term: str
    entries: tuple[dict[str, Any], ...]
    reason: DictionarySuggestionReason


@dataclass(frozen=True)
class DictionaryLookupResult:
    """Structured result separating authoritative matches from suggestions."""

    requested_term: str
    match: DictionaryMatch | None = None
    suggestion: DictionarySuggestion | None = None


@dataclass(frozen=True)
class PronunciationProvenance:
    """One source-owned classification attached to a dictionary pronunciation."""

    category: PronunciationProvenanceCategory
    key: str
    label: str
    detail: str = ""


@dataclass(frozen=True)
class PronunciationOption:
    """One normalized dictionary pronunciation and its available provenance."""

    value: str
    provenance: tuple[PronunciationProvenance, ...] = ()


def merge_pronunciation_options(
    *option_groups: tuple[PronunciationOption, ...] | list[PronunciationOption],
) -> tuple[PronunciationOption, ...]:
    """Merge readings by value while preserving distinct provenance records."""

    values: dict[str, str] = {}
    provenance_by_value: dict[
        str,
        dict[tuple[str, str], PronunciationProvenance],
    ] = {}
    for options in option_groups:
        for option in options:
            value = option.value.strip()
            if not value:
                continue
            key = value.casefold()
            values.setdefault(key, value)
            provenance = provenance_by_value.setdefault(key, {})
            for item in option.provenance:
                provenance.setdefault((item.category, item.key), item)
    return tuple(
        PronunciationOption(
            value=values[key],
            provenance=tuple(provenance_by_value[key].values()),
        )
        for key in values
    )


@dataclass(frozen=True)
class DictionarySenseData:
    """One dictionary definition with its associated pronunciations."""

    definition: str
    pronunciation_options: tuple[PronunciationOption, ...]
    usage_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class WordAudioInput:
    """Prepared word-audio input for a language-specific TTS provider."""

    display_pronunciation: str
    tts_input: str
    anki_field_updates: Mapping[str, str]


@dataclass(frozen=True)
class GeneratedWordAudioInput:
    """Prepared word-audio input for generated card candidates."""

    term_text: str
    pronunciation_hint: str


@dataclass(frozen=True)
class DictionaryBundle:
    """Template-neutral dictionary data for one generated card candidate."""

    part_of_speech_key: str
    part_of_speech_label: str
    definitions: tuple[str, ...]
    example_text: str
    pronunciation: str
    source_url: str
    entries: tuple[dict[str, Any], ...] = ()
    senses: tuple[DictionarySenseData, ...] = ()
    pronunciation_options: tuple[PronunciationOption, ...] = ()
    example_translation: str = ""
    etymology_number: int = 0

    @property
    def family_label(self) -> str:
        label = self.part_of_speech_label or "POS"
        return f"{label} · Etymology {self.etymology_number}" if self.etymology_number else label


@dataclass(frozen=True)
class DictionarySeed:
    """Dictionary data used when no richer language-specific bundle exists."""

    definitions: tuple[str, ...]
    pronunciation: str
    part_of_speech_label: str = ""


@dataclass(frozen=True)
class DictionaryForms:
    """Canonical and alternate written forms resolved from dictionary evidence."""

    primary: str
    secondary: str
    alternates: tuple[str, ...] = ()


@dataclass(frozen=True)
class PreparedSentenceAudioInput:
    """Prepared sentence-audio input for generated and translated content."""

    sentence_text: str
    term_text: str
    pronunciation_hint: str


@dataclass(frozen=True)
class LanguageExample:
    """Language-specific add-card example sentence result."""

    text: str
    source: str
    flag: str = ""
    translation: str = ""


class LanguagePack:
    """Language-specific operations used by card workflows."""

    pack_id: str

    def tatoeba_language_code(self) -> str:
        """Return the Tatoeba source-language code for this pack."""

        raise NotImplementedError

    def lookup_terms(self, word: str) -> list[str]:
        """Return equivalent terms to use when searching existing notes."""

        raise NotImplementedError

    def dictionary_lookup(
        self,
        term: str,
        *,
        policy: DictionaryLookupPolicy,
    ) -> DictionaryLookupResult:
        """Return an authoritative match and, when allowed, a suggestion."""

        raise NotImplementedError

    def script_forms(
        self,
        term: str,
        entry_rows: list[dict],
        matched_term: str = "",
    ) -> DictionaryForms:
        """Return primary, secondary, and alternate written forms."""

        raise NotImplementedError

    def dictionary_seed(
        self,
        primary: str,
        secondary: str,
        term: str,
        part_of_speech_label: str = "",
    ) -> DictionarySeed:
        """Return dictionary seed data for generated card candidates."""

        raise NotImplementedError

    def dictionary_bundles(
        self,
        entry_rows: list[dict],
        term: str,
        primary: str,
        secondary: str,
        matched_term: str,
        seed: DictionarySeed,
    ) -> list[DictionaryBundle]:
        """Return language-specific definition bundles for generated cards."""

        raise NotImplementedError

    def dictionary_source_url(self, matched_term: str, has_entries: bool) -> str:
        """Return the source URL for dictionary-derived card data."""

        raise NotImplementedError

    def usage_notes(self, bundles: list[DictionaryBundle], primary: str, term: str) -> str:
        """Return template-ready usage notes for dictionary-derived card data."""

        raise NotImplementedError

    def alternate_forms(self, term: str, primary: str, secondary: str) -> list[str]:
        """Return useful alternate written forms for a term."""

        raise NotImplementedError

    def missing_entry_redirect_candidates(
        self,
        term: str,
        primary: str,
        secondary: str,
        alternate_forms: list[str],
    ) -> list[str]:
        """Return authoritative redirect targets when dictionary entries are absent."""

        raise NotImplementedError

    def canonical_lookup_term(self, term: str) -> str:
        """Return a normalized term to retry note lookup."""

        raise NotImplementedError

    def secondary_form(self, term: str) -> str:
        """Return the secondary written form for a term when available."""

        raise NotImplementedError

    def normalize_pronunciation(self, pronunciation: str, primary: str) -> str:
        """Return display/audio pronunciation for a term."""

        raise NotImplementedError

    def character_breakdown(self, primary: str, secondary: str) -> str:
        """Return template-ready character breakdown content."""

        raise NotImplementedError

    def example_lookup_terms(self, primary: str, secondary: str, term: str) -> list[str]:
        """Return de-duplicated terms used for example sentence search."""

        raise NotImplementedError

    def add_card_example(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        pos_label: str,
        definitions: tuple[str, ...],
    ) -> LanguageExample | None:
        """Return a language-native add-card example before generic providers."""

        del term, primary, secondary, pos_label, definitions
        return None

    def format_example_html(self, example_text: str, primary: str, secondary: str) -> str:
        """Return escaped template-ready example HTML with term highlighting."""

        raise NotImplementedError

    def generated_word_audio_input(
        self,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> GeneratedWordAudioInput:
        """Return TTS input for generated candidate word audio."""

        raise NotImplementedError

    def generated_sentence_audio_input(
        self,
        example_html: str,
        primary: str,
        term: str,
        pronunciation: str,
    ) -> PreparedSentenceAudioInput:
        """Return TTS input for generated candidate sentence audio."""

        raise NotImplementedError

    def translation_pronunciation_audio_input(
        self,
        text: str,
    ) -> PreparedSentenceAudioInput:
        """Return TTS input for translated message pronunciation controls."""

        raise NotImplementedError

    def prepare_word_audio_input(self, pronunciation_text: str) -> WordAudioInput:
        """Return TTS input and field updates for a word pronunciation override."""

        raise NotImplementedError

    def prepare_sentence_audio_input(self, pronunciation_text: str) -> str:
        """Return TTS input for a sentence pronunciation override."""

        raise NotImplementedError


@dataclass(frozen=True)
class LanguagePackRegistry:
    """Lookup table for configured language packs."""

    packs: Mapping[str, LanguagePack]

    def get(self, pack_id: str) -> LanguagePack:
        """Return a language pack by id."""

        try:
            return self.packs[pack_id]
        except KeyError as exc:
            raise ValueError(f"unknown language pack: {pack_id}") from exc
