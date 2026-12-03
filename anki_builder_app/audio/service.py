"""Language-aware audio synthesis service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .models import AudioRequest, AudioResult

if TYPE_CHECKING:
    from anki_builder_app.languages.registry import LanguageRegistry


@dataclass(slots=True)
class AudioService:
    """Route generic audio requests through the selected language adapter."""

    languages: LanguageRegistry

    def synthesize(self, request: AudioRequest) -> AudioResult:
        """Return synthesized audio for a language-aware request."""
        return self.languages.get(request.language_id).synthesize(request)

    def strip_html_for_tts(self, language_id: str, text: str) -> str:
        """Return text normalized for TTS by the selected language support."""
        return self.languages.get(language_id).strip_html_for_tts(text)
