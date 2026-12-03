"""Language-neutral translation services and evidence models."""

from .audio import TranslationAudioService
from .detection import (
    LanguageDirectionDetector,
    LinguaTextLanguageIdentifier,
    TextLanguageIdentifier,
)
from .languages import (
    PlainTranslationReadings,
    TranslationLanguage,
    TranslationLanguageRegistry,
    TranslationSourceRules,
)
from .models import (
    DetectedTranslation,
    ReadingAnnotation,
    SpellingSuggestion,
    TranslationAttempt,
    TranslationLanguageInfo,
    TranslationReading,
    TranslationResult,
)
from .workflow import DeepLTranslator, TranslationWorkflow

__all__ = [
    "DeepLTranslator",
    "DetectedTranslation",
    "LanguageDirectionDetector",
    "LinguaTextLanguageIdentifier",
    "TextLanguageIdentifier",
    "PlainTranslationReadings",
    "TranslationLanguage",
    "TranslationLanguageRegistry",
    "TranslationLanguageInfo",
    "TranslationSourceRules",
    "ReadingAnnotation",
    "SpellingSuggestion",
    "TranslationReading",
    "TranslationAttempt",
    "TranslationResult",
    "TranslationAudioService",
    "TranslationWorkflow",
]
