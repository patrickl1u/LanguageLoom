"""Injected registry of translation languages and their optional reading services."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Protocol

from .models import TranslationLanguageInfo, TranslationReading


class TranslationReadings(Protocol):
    def analyze(
        self, text: str, *, suggest_correction: bool = False
    ) -> TranslationReading: ...


@dataclass(frozen=True)
class PlainTranslationReadings:
    def analyze(
        self, text: str, *, suggest_correction: bool = False
    ) -> TranslationReading:
        return TranslationReading(text, text)


@dataclass(frozen=True)
class TranslationSourceRules:
    script_pattern: str = ""
    unambiguous_pattern: str = ""
    exact_entry: Callable[[str], bool] | None = None

    def recognizes(self, text: str) -> bool:
        return bool(self.script_pattern and re.search(self.script_pattern, text))

    def unambiguous(self, text: str) -> bool:
        return bool(
            self.unambiguous_pattern and re.search(self.unambiguous_pattern, text)
        )

    def accepts_detected_script(self, text: str) -> bool:
        return self.exact_entry(text) if self.exact_entry else True


@dataclass(frozen=True)
class TranslationLanguage:
    info: TranslationLanguageInfo
    readings: TranslationReadings
    source_rules: TranslationSourceRules


class TranslationLanguageRegistry:
    def __init__(
        self,
        languages: tuple[TranslationLanguage, ...],
        *,
        pivot: str,
        default_study: str,
    ) -> None:
        self._languages = {language.info.code: language for language in languages}
        if len(self._languages) != len(languages):
            raise ValueError("translation language codes must be unique")
        self._aliases: dict[str, str] = {}
        for language in languages:
            for alias in (language.info.code, *language.info.aliases):
                key = alias.strip().casefold()
                if not key or key in self._aliases:
                    raise ValueError(
                        "translation language aliases must be unique and nonempty"
                    )
                self._aliases[key] = language.info.code
        self.pivot = self.get(pivot)
        self.default_study = self.study(default_study)

    def get(self, value: str) -> TranslationLanguage:
        code = self._aliases.get(value.strip().casefold())
        if code is None:
            raise ValueError(f"unsupported translation language: {value}")
        return self._languages[code]

    def study(self, value: str) -> TranslationLanguage:
        language = self.get(value)
        if language.info.code == self.pivot.info.code:
            raise ValueError("choose a study language as the translation target")
        return language

    def all(self) -> tuple[TranslationLanguage, ...]:
        return tuple(self._languages.values())

    def study_languages(self) -> tuple[TranslationLanguage, ...]:
        return tuple(language for language in self.all() if language is not self.pivot)
