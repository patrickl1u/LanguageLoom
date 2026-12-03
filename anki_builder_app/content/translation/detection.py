"""Translation direction detection using configured languages and source policies."""

from __future__ import annotations

from typing import Protocol
import unicodedata

from .languages import TranslationLanguageRegistry
from .models import DetectedTranslation


class TextLanguageIdentifier(Protocol):
    def identify(self, text: str) -> str | None: ...


class LinguaTextLanguageIdentifier:
    def __init__(self, languages: TranslationLanguageRegistry) -> None:
        from lingua import IsoCode639_1, Language, LanguageDetectorBuilder

        self._codes = {
            Language.from_iso_code_639_1(
                getattr(IsoCode639_1, language.info.code.upper())
            ): language.info.code
            for language in languages.all()
        }
        self._detector = LanguageDetectorBuilder.from_languages(*self._codes).build()

    def identify(self, text: str) -> str | None:
        return self._codes.get(self._detector.detect_language_of(text))


class LanguageDirectionDetector:
    def __init__(
        self, languages: TranslationLanguageRegistry, identifier: TextLanguageIdentifier
    ) -> None:
        self.languages = languages
        self.identifier = identifier

    def detect(
        self, text: str, target_language: str | None = None
    ) -> DetectedTranslation | None:
        value = text.strip()
        if not value:
            return None
        selected = self.languages.study(
            target_language or self.languages.default_study.info.code
        )
        pivot = self.languages.pivot.info.code
        if value.startswith("%"):
            value = value[1:].strip()
            return (
                DetectedTranslation(value, pivot, selected.info.code) if value else None
            )
        for language in self.languages.study_languages():
            if language.source_rules.unambiguous(value):
                return DetectedTranslation(value, language.info.code, pivot)
        if selected.source_rules.recognizes(value):
            return (
                DetectedTranslation(value, selected.info.code, pivot)
                if selected.source_rules.accepts_detected_script(value)
                else None
            )
        letters = [char for char in value if char.isalpha()]
        if not letters or any(
            "LATIN" not in unicodedata.name(char, "") for char in letters
        ):
            return None
        detected = self.identifier.identify(value)
        if detected == selected.info.code:
            return DetectedTranslation(value, selected.info.code, pivot)
        return DetectedTranslation(value, pivot, selected.info.code)
