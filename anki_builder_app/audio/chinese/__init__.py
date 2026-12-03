"""Chinese-specific audio synthesis pipeline."""

from .pipeline import (
    ChineseAudioPipeline,
    ChineseTtsSettings,
    WORD_AUDIO_PAD_SECONDS,
    build_sentence_tts_input,
    build_tts_input,
)

__all__ = [
    "ChineseAudioPipeline",
    "ChineseTtsSettings",
    "WORD_AUDIO_PAD_SECONDS",
    "build_sentence_tts_input",
    "build_tts_input",
]
