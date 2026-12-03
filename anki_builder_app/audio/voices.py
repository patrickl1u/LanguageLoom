"""Immutable voice presets; user choices never mutate shared provider engines."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from anki_builder_app.libs.tts.indextts import EMO_VECTOR


@dataclass(frozen=True, slots=True)
class EdgeVoiceSettings:
    voice: str


@dataclass(frozen=True, slots=True)
class IndexVoiceSettings:
    reference: Literal["configured"]
    emotion_vector: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class VoicePreset:
    preset_id: str
    language_id: str
    label: str
    description: str
    settings: EdgeVoiceSettings | IndexVoiceSettings


CHINESE_INDEX_VOICE = VoicePreset(
    "zh-index-current", "zh", "IndexTTS — current custom voice",
    "Configured reference voice and emotion settings",
    IndexVoiceSettings("configured", tuple(float(value) for value in EMO_VECTOR)),
)
CHINESE_DEFAULT_VOICE = VoicePreset(
    "zh-edge-yunjhe", "zh", "YunJhe — Taiwan, male",
    "Microsoft Edge TTS · Taiwanese Mandarin",
    EdgeVoiceSettings("zh-TW-YunJheNeural"),
)
CHINESE_VOICES = (
    CHINESE_DEFAULT_VOICE,
    VoicePreset(
        "zh-edge-yunxi", "zh", "Yunxi — mainland, male",
        "Microsoft Edge TTS · mainland Mandarin",
        EdgeVoiceSettings("zh-CN-YunxiNeural"),
    ),
    VoicePreset(
        "zh-edge-hsiaochen", "zh", "HsiaoChen — Taiwan, female",
        "Microsoft Edge TTS · Taiwanese Mandarin",
        EdgeVoiceSettings("zh-TW-HsiaoChenNeural"),
    ),
    CHINESE_INDEX_VOICE,
)


def voice_preset(preset_id: str, language_id: str) -> VoicePreset:
    """Resolve only supported presets for the requested language."""

    for preset in CHINESE_VOICES:
        if preset.preset_id == preset_id and preset.language_id == language_id:
            return preset
    raise ValueError("Unsupported voice for this language.")


@dataclass(frozen=True, slots=True)
class ChineseVoiceSelection:
    """One operation's snapshot, also shared by its translation/practice audio."""

    preset: VoicePreset
