"""Generic audio synthesis request and result models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from anki_builder_app.libs.tts.priority import TtsPriority

from .voices import VoicePreset


class AudioRole(StrEnum):
    """Role-specific synthesis modes used by language decks."""

    WORD = "word"
    SENTENCE = "sentence"
    RAW = "raw"


@dataclass(frozen=True, slots=True)
class AudioRequest:
    """Language-aware audio synthesis request."""

    language_id: str
    role: AudioRole
    text: str = ""
    term: str = ""
    reading: str = ""
    voice: str = ""
    output_dir: str | Path = "media"
    force_refresh: bool = False
    deadline_monotonic: float | None = None
    preset: VoicePreset | None = None
    priority: TtsPriority = TtsPriority.INTERACTIVE
    strict_voice: bool = False


@dataclass(frozen=True, slots=True)
class AudioResult:
    """Synthesized audio field and local path."""

    sound_field: str
    path: Path | None
