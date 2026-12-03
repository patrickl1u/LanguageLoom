"""Practice audio helpers built on the existing Chinese TTS pipeline."""

from __future__ import annotations

from pathlib import Path

from anki_builder_app.practice.domain.models import PracticeCard

from .tts import PracticeTTSService


class PracticeAudioService:
    """Generate Discord-only practice audio without modifying Anki."""

    def __init__(
        self,
        tts_service: PracticeTTSService,
    ) -> None:
        self.tts_service = tts_service

    def synthesize_example_audio(self, card: PracticeCard) -> Path | None:
        """Return MP3 path for a card example, using existing reference voice/emotion vector."""
        if not card.example_text.strip():
            return None
        return self.tts_service.synthesize_sentence_audio(
            card.example_text,
            term=card.traditional or card.simplified,
            pinyin=card.pinyin,
        )

    def synthesize_text_audio(self, text: str, label: str = "practice") -> Path | None:
        """Return MP3 path for arbitrary practice text."""
        cleaned = text.strip()
        if not cleaned:
            return None
        return self.tts_service.synthesize_sentence_audio(
            cleaned,
            term=label,
            pinyin="",
        )
