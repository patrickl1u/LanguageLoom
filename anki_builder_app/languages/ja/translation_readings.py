"""Adapt Japanese reading evidence to the shared translation presentation model."""

from __future__ import annotations

from dataclasses import dataclass

from anki_builder_app.content.translation.languages import TranslationSourceRules
from anki_builder_app.content.translation.models import (
    ReadingAnnotation,
    SpellingSuggestion,
    TranslationReading,
)
from anki_builder_app.languages.ja.analysis.furigana import FuriganaSegment
from anki_builder_app.languages.ja.analysis.reading_hints import (
    HAN_RE,
    JapaneseReadingAnalysis,
    JapaneseReadingService,
)
from anki_builder_app.languages.ja.translation import JmDictJapaneseTextEvidence

KANA_PATTERN = r"[\u3040-\u30ff\u31f0-\u31ff]"
HAN_KANA_PATTERN = r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af々〆〇\u3040-\u30ff\u31f0-\u31ff]"


def _annotations(
    text: str, reading: str, segments: tuple[FuriganaSegment, ...]
) -> tuple[ReadingAnnotation, ...]:
    if not reading or not HAN_RE.search(text):
        return (ReadingAnnotation(text),)
    if not segments:
        return (ReadingAnnotation(text, reading),)
    return tuple(
        ReadingAnnotation(part.text, part.kana if HAN_RE.search(part.text) else "")
        for part in segments
    )


def japanese_translation_reading(
    analysis: JapaneseReadingAnalysis,
) -> TranslationReading:
    annotations = (
        (ReadingAnnotation(analysis.text),)
        if analysis.unresolved or analysis.unavailable
        else tuple(
            annotation
            for span in analysis.spans
            for annotation in _annotations(span.text, span.kana, span.segments)
        )
    )
    if not annotations:
        annotations = (ReadingAnnotation(analysis.text),)
    romanization = (
        " ".join(span.romaji or span.text for span in analysis.spans).strip()
        if not analysis.unresolved
        and not analysis.unavailable
        and any(span.romaji for span in analysis.spans)
        else ""
    )
    suggestion = analysis.suggestion
    proposed = (
        SpellingSuggestion(
            suggestion.original_text,
            suggestion.corrected_text,
            suggestion.original_form,
            suggestion.corrected_form,
            suggestion.kana,
            suggestion.romaji,
            _annotations(
                suggestion.corrected_form, suggestion.kana, suggestion.segments
            ),
            "Suggested Japanese spelling",
        )
        if suggestion
        else None
    )
    return TranslationReading(
        analysis.text,
        analysis.display,
        annotations,
        romanization,
        "Romaji",
        analysis.guidance,
        "Japanese readings are unavailable for part of this text."
        if analysis.unresolved or analysis.unavailable
        else "",
        proposed,
    )


@dataclass(frozen=True)
class JapaneseTranslationReadings:
    service: JapaneseReadingService

    def analyze(
        self, text: str, *, suggest_correction: bool = False
    ) -> TranslationReading:
        return japanese_translation_reading(
            self.service.analyze(text, suggest_correction=suggest_correction)
        )


def japanese_translation_source_rules(
    evidence: JmDictJapaneseTextEvidence,
) -> TranslationSourceRules:
    return TranslationSourceRules(
        HAN_KANA_PATTERN, KANA_PATTERN, evidence.has_exact_entry
    )
