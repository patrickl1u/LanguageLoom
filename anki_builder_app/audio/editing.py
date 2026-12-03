"""Immutable provider selection for a manual audio editor."""

from dataclasses import dataclass

from .voices import CHINESE_INDEX_VOICE, EdgeVoiceSettings, VoicePreset


@dataclass(frozen=True, slots=True)
class AudioEditContext:
    language_id: str
    preset: VoicePreset | None

    @property
    def spoken_text(self) -> bool:
        return self.language_id == "zh" and self.preset is not None and isinstance(
            self.preset.settings, EdgeVoiceSettings
        )

    @property
    def voice_label(self) -> str:
        if self.preset is not None:
            return self.preset.label
        return CHINESE_INDEX_VOICE.label if self.language_id == "zh" else "Japanese voice"

    def require_current(self, current: "AudioEditContext") -> None:
        if self != current:
            raise ValueError("Your voice changed. Reopen the audio editor before generating a preview.")


SPOKEN_TEXT_HELP = (
    "Chinese, English and codes such as A4 are allowed. "
    "Edge reads this as text, not pinyin or SSML. "
    "This changes what the selected voice reads, not the card text or pinyin. "
    "Pronunciation is not guaranteed; listen to the preview before saving."
)

SPOKEN_TEXT_PLACEHOLDER = "Chinese, English and A4-style codes are OK; not pinyin or SSML. Listen before saving."
