"""Audio facade for word and sentence synthesis."""

from __future__ import annotations

from pathlib import Path

from anki_builder_app.libs.tts.priority import TtsPriority

from .models import AudioRequest, AudioRole
from .editing import AudioEditContext
from .service import AudioService
from .voices import VoicePreset


class AudioSynthesisFacade:
    """Provide a small stable interface over the TTS subsystem."""

    def __init__(
        self, service: AudioService, language_id: str, *, preset: VoicePreset | None = None,
    ) -> None:
        if preset is not None and preset.language_id != language_id:
            raise ValueError("Voice preset does not match audio language.")
        self.service = service
        self.language_id = language_id
        self.preset = preset

    @property
    def edit_context(self) -> AudioEditContext:
        return AudioEditContext(self.language_id, self.preset)

    def synthesize_word(
        self,
        trad: str,
        pinyin: str = "",
        output_dir: str | Path = "media",
        force_refresh: bool = False,
        *,
        deadline_monotonic: float | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        strict_voice: bool = False,
    ) -> tuple[str, Path | None]:
        """Return Anki sound field and path for word audio."""
        result = self.service.synthesize(
            AudioRequest(
                language_id=self.language_id,
                role=AudioRole.WORD,
                preset=self.preset,
                term=trad,
                reading=pinyin,
                output_dir=output_dir,
                force_refresh=force_refresh,
                deadline_monotonic=deadline_monotonic,
                priority=priority,
                strict_voice=strict_voice,
            )
        )
        return result.sound_field, result.path

    def synthesize_sentence(
        self,
        sentence: str,
        term: str,
        pinyin: str,
        output_dir: str,
        force_refresh: bool = False,
        *,
        deadline_monotonic: float | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        strict_voice: bool = False,
    ) -> tuple[str, Path | None]:
        """Return Anki sound field and path for sentence audio."""
        result = self.service.synthesize(
            AudioRequest(
                language_id=self.language_id,
                role=AudioRole.SENTENCE,
                preset=self.preset,
                text=sentence,
                term=term,
                reading=pinyin,
                output_dir=output_dir,
                force_refresh=force_refresh,
                deadline_monotonic=deadline_monotonic,
                priority=priority,
                strict_voice=strict_voice,
            )
        )
        return result.sound_field, result.path

    def strip_html_for_tts(self, text: str) -> str:
        """Return text normalized for TTS from an HTML field."""
        return self.service.strip_html_for_tts(self.language_id, text)

    def synthesize_raw(
        self,
        text: str,
        output_dir: str | Path = "media",
        *,
        deadline_monotonic: float | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        strict_voice: bool = False,
    ) -> tuple[str, Path | None]:
        """Synthesize raw wav audio through the underlying TTS subsystem."""
        result = self.service.synthesize(
            AudioRequest(
                language_id=self.language_id,
                role=AudioRole.RAW,
                preset=self.preset,
                text=text,
                output_dir=output_dir,
                deadline_monotonic=deadline_monotonic,
                priority=priority,
                strict_voice=strict_voice,
            )
        )
        return result.sound_field, result.path
