"""Language-neutral translation metadata and reading evidence."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TranslationLanguageInfo:
    code: str
    name: str
    direction_key: str
    provider_source: str
    provider_target: str
    aliases: tuple[str, ...] = ()
    pack_id: str | None = None
    supports_cards: bool = False
    supports_pronunciation: bool = False


@dataclass(frozen=True)
class ReadingAnnotation:
    text: str
    reading: str = ""


@dataclass(frozen=True)
class SpellingSuggestion:
    original_text: str
    corrected_text: str
    original_form: str
    corrected_form: str
    reading: str
    romanization: str
    annotations: tuple[ReadingAnnotation, ...]
    label: str

    @property
    def display(self) -> str:
        reading = " · ".join(
            value for value in (self.reading, self.romanization) if value
        )
        return f"{self.corrected_form}（{reading}）" if reading else self.corrected_form


@dataclass(frozen=True)
class TranslationReading:
    text: str
    display: str
    annotations: tuple[ReadingAnnotation, ...] = ()
    romanization: str = ""
    romanization_label: str = ""
    guidance: str = ""
    notice: str = ""
    suggestion: SpellingSuggestion | None = None


@dataclass(frozen=True)
class TranslationResult:
    source_language: TranslationLanguageInfo
    target_language: TranslationLanguageInfo
    study_language: TranslationLanguageInfo
    translated_text: str
    source_text_for_anki: str
    reading: TranslationReading

    @property
    def direction(self) -> str:
        return f"{self.source_language.direction_key}_to_{self.target_language.direction_key}"

    @property
    def reading_display(self) -> str:
        return self.reading.display

    @property
    def card_language_code(self) -> str:
        return self.study_language.code


@dataclass(frozen=True)
class DetectedTranslation:
    text_to_translate: str
    source_language: str
    target_language: str


@dataclass(frozen=True)
class TranslationAttempt:
    target_language: str
    result: TranslationResult | None = None
    error: str = ""

    def __post_init__(self) -> None:
        if (self.result is None) == (not self.error):
            raise ValueError("translation attempt requires exactly one result or error")
