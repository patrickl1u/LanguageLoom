"""Translation workflow shared by Discord and web, using injected language services."""

from __future__ import annotations

from typing import Protocol

from .detection import LanguageDirectionDetector
from .languages import TranslationLanguageRegistry
from .models import DetectedTranslation, TranslationAttempt, TranslationResult


class TranslationInputError(ValueError):
    """Public input guidance, distinct from private provider diagnostics."""


class TranslationProvider(Protocol):
    def translate(
        self, text: str, target_lang: str, *, source_lang: str | None = None
    ) -> str: ...


class BatchTranslationProvider(Protocol):
    def translate_many(
        self, texts: tuple[str, ...], target_lang: str, *, source_lang: str
    ) -> tuple[str, ...]: ...


class DeepLTranslator:
    def __init__(self, api_key: str) -> None:
        if not api_key:
            raise ValueError("DEEPL_API_KEY is required for translation")
        import deepl

        self._client = deepl.DeepLClient(api_key)

    def translate(
        self, text: str, target_lang: str, *, source_lang: str | None = None
    ) -> str:
        return str(
            self._client.translate_text(
                text, target_lang=target_lang, source_lang=source_lang
            )
        )

    def translate_many(
        self, texts: tuple[str, ...], target_lang: str, *, source_lang: str
    ) -> tuple[str, ...]:
        if not texts:
            return ()
        results = self._client.translate_text(
            list(texts), target_lang=target_lang, source_lang=source_lang
        )
        if not isinstance(results, list) or len(results) != len(texts):
            raise ValueError("Translation batch does not match its inputs")
        return tuple(result.text for result in results)


class TranslationWorkflow:
    def __init__(
        self,
        detector: LanguageDirectionDetector,
        translator: TranslationProvider,
        languages: TranslationLanguageRegistry,
    ) -> None:
        self._detector = detector
        self._translator = translator
        self.languages = languages

    def correct_spelling(
        self, original_text: str, corrected_text: str, language_code: str
    ) -> TranslationResult:
        language = self.languages.study(language_code)
        suggestion = language.readings.analyze(
            original_text, suggest_correction=True
        ).suggestion
        if suggestion is None or suggestion.corrected_text != corrected_text:
            raise TranslationInputError(
                "This spelling suggestion is no longer available. Translate the original text again."
            )
        return self.translate_from(suggestion.corrected_text, language.info.code)

    def translate_message(
        self, message_text: str, target_language: str | None = None
    ) -> TranslationResult | None:
        text = message_text.strip()
        if not text or not any(char.isalpha() for char in text):
            return None
        language = self.languages.study(
            target_language or self.languages.default_study.info.code
        )
        if not text.startswith("%") and language.source_rules.recognizes(text):
            return self.translate_from(text, language.info.code)
        detected = self._detector.detect(message_text, language.info.code)
        return self._translate_detected(detected) if detected else None

    def translate_from(
        self, message_text: str, source_language: str
    ) -> TranslationResult:
        text = message_text.strip()
        if not text or not any(char.isalpha() for char in text):
            names = " or ".join(
                language.info.name for language in self.languages.study_languages()
            )
            raise ValueError(f"Enter {names} text to translate.")
        source = self.languages.study(source_language)
        return self._translate_detected(
            DetectedTranslation(text, source.info.code, self.languages.pivot.info.code),
            explicit_source=True,
        )

    def translate_english_to_targets(
        self, message_text: str, target_languages: tuple[str, ...]
    ) -> tuple[TranslationAttempt, ...]:
        targets = tuple(
            dict.fromkeys(
                self.languages.study(target).info.code for target in target_languages
            )
        )
        if not targets:
            raise ValueError("at least one translation target is required")
        detections = []
        for target in targets:
            detected = self._detector.detect(message_text, target)
            if (
                detected is None
                or detected.source_language != self.languages.pivot.info.code
            ):
                raise TranslationInputError(
                    "target='both' is available only when the source text is English"
                )
            detections.append((target, detected))
        attempts = []
        for target, detected in detections:
            try:
                attempts.append(
                    TranslationAttempt(
                        target, result=self._translate_detected(detected)
                    )
                )
            except Exception as exc:
                attempts.append(
                    TranslationAttempt(target, error=str(exc) or type(exc).__name__)
                )
        return tuple(attempts)

    def _translate_detected(
        self, detected: DetectedTranslation, *, explicit_source: bool = False
    ) -> TranslationResult:
        source = self.languages.get(detected.source_language)
        target = self.languages.get(detected.target_language)
        arguments = (
            {"source_lang": source.info.provider_source} if explicit_source else {}
        )
        text = self._translator.translate(
            detected.text_to_translate, target.info.provider_target, **arguments
        ).strip()
        if not text:
            raise ValueError("Translation service returned empty text.")
        study = source if target is self.languages.pivot else target
        card_text = (
            detected.text_to_translate if target is self.languages.pivot else text
        )
        reading = study.readings.analyze(card_text, suggest_correction=source is study)
        return TranslationResult(
            source.info, target.info, study.info, text, card_text, reading
        )
