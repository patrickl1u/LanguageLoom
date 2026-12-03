"""Practice TTS service that preserves the existing Chinese TTS sound."""

from __future__ import annotations

from pathlib import Path

from anki_builder_app.audio.facade import AudioSynthesisFacade


class PracticeTTSService:
    """Generate practice audio through the existing Chinese TTS pipeline."""

    def __init__(
        self,
        output_dir: Path,
        audio_facade: AudioSynthesisFacade,
    ) -> None:
        self.output_dir = output_dir
        self.audio_facade = audio_facade

    def synthesize_word_audio(self, word: str, pinyin: str = "") -> Path | None:
        """Return MP3 path for one vocabulary word, or None on failure."""
        if not word.strip():
            return None
        _sound_tag, path = self.audio_facade.synthesize_word(
            trad=word.strip(),
            pinyin=pinyin,
            output_dir=str(self.output_dir),
        )
        return path

    def synthesize_sentence_audio(
        self,
        sentence: str,
        term: str = "",
        pinyin: str = "",
    ) -> Path | None:
        """Return MP3 path for one sentence or passage, or None on failure."""
        if not sentence.strip():
            return None
        _sound_tag, path = self.audio_facade.synthesize_sentence(
            sentence=sentence.strip(),
            term=term,
            pinyin=pinyin,
            output_dir=str(self.output_dir),
        )
        return path

    def synthesize_raw_audio(self, text: str) -> Path | None:
        """Return MP3 path for raw TTS input text, or None on failure."""
        if not text.strip():
            return None
        _sound_tag, path = self.audio_facade.synthesize_raw(
            text=text.strip(),
            output_dir=str(self.output_dir),
        )
        return path
