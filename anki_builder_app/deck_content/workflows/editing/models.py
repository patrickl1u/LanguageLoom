"""Immutable models and typed failures for edit audio workflows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.languages import PreparedSentenceAudioInput
from anki_builder_app.audio.editing import AudioEditContext


@dataclass(frozen=True)
class PreparedExampleSentenceAudio:
    """Example HTML plus language-prepared sentence TTS input."""

    example_html: str
    audio_input: PreparedSentenceAudioInput


@dataclass(frozen=True)
class WordAudioPreview:
    """One unsaved pronunciation and its generated word audio."""

    pronunciation_input: str
    display_pronunciation: str
    tts_input: str
    anki_field_updates: tuple[tuple[str, str], ...]
    audio_field: str
    audio_path: Path
    original_audio_field: str
    edit_context: AudioEditContext | None = None

    def __post_init__(self) -> None:
        if not self.pronunciation_input.strip():
            raise ValueError("word audio pronunciation input cannot be empty")
        if not self.tts_input.strip():
            raise ValueError("word audio TTS input cannot be empty")
        if not self.audio_field.strip():
            raise ValueError("word audio field cannot be empty")


@dataclass(frozen=True)
class SentenceAudioPreview:
    """One unsaved example sentence and its generated preview audio."""

    sentence_text: str
    pronunciation_text: str
    example_html: str
    example_source: str
    example_flag: str
    audio_field: str
    audio_path: Path
    original_audio_field: str
    example_translation: str = ""
    custom_audio: bool = False
    edit_context: AudioEditContext | None = None

    def __post_init__(self) -> None:
        if not self.sentence_text.strip():
            raise ValueError("sentence preview text cannot be empty")
        if not self.example_html.strip():
            raise ValueError("sentence preview HTML cannot be empty")
        if not self.audio_field.strip():
            raise ValueError("sentence preview audio field cannot be empty")


class SentenceAudioUnavailableError(RuntimeError):
    """Raised when sentence synthesis does not produce a usable media file."""


class WordAudioUnavailableError(RuntimeError):
    """Raised when word synthesis does not produce a usable media file."""


class EditMediaUnavailableError(ValueError):
    """Required edit media cannot safely be uploaded before the field write."""

    def __init__(self) -> None:
        super().__init__(
            "Preview audio is unavailable. Generate a new preview before saving."
        )


class InvalidSentencePronunciationError(ValueError):
    """Raised when a pronunciation-only sentence input cannot be synthesized."""
