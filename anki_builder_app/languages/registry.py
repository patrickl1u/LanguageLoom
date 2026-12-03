"""Language support registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from anki_builder_app.audio.models import AudioRequest, AudioResult

from .chinese.audio import ChineseAudioAdapter
from .ja.audio import JapaneseAudioAdapter


class LanguageAudioAdapter(Protocol):
    """Language-specific audio synthesis adapter."""

    engine_id: str
    version: str

    def synthesize(self, request: AudioRequest) -> AudioResult:
        """Return synthesized audio for the request."""

    def strip_html_for_tts(self, text: str) -> str:
        """Return plain text suitable for TTS."""


@dataclass(slots=True)
class LanguageRegistry:
    """Lookup table for language support implementations."""

    _languages: dict[str, LanguageAudioAdapter] = field(default_factory=dict)

    def register(self, language_id: str, adapter: LanguageAudioAdapter) -> None:
        """Register or replace one language's audio adapter."""
        normalized_id = language_id.strip()
        if not normalized_id:
            raise ValueError("language id cannot be empty")
        self._languages[normalized_id] = adapter

    def get(self, language_id: str) -> LanguageAudioAdapter:
        """Return a registered language audio adapter."""
        try:
            return self._languages[language_id]
        except KeyError as exc:
            known = ", ".join(sorted(self._languages)) or "none"
            raise KeyError(f"unknown language {language_id!r}; registered: {known}") from exc

    def ids(self) -> tuple[str, ...]:
        """Return registered language ids."""
        return tuple(sorted(self._languages))


def create_default_language_registry(
    chinese_audio: ChineseAudioAdapter,
    japanese_audio: JapaneseAudioAdapter,
) -> LanguageRegistry:
    """Return a registry with current language audio adapters."""
    registry = LanguageRegistry()
    registry.register("zh", chinese_audio)
    registry.register("ja", japanese_audio)
    return registry
