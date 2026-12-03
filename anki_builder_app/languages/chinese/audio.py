"""Chinese audio adapter."""

from __future__ import annotations

from anki_builder_app.audio.chinese.pipeline import ChineseAudioPipeline
from anki_builder_app.audio.models import AudioRequest, AudioResult, AudioRole
from anki_builder_app.audio.voices import EdgeVoiceSettings, voice_preset


class ChineseAudioAdapter:
    """Route generic audio requests to the existing Chinese TTS pipeline."""

    engine_id = "indextts-edge"
    version = "3"

    def __init__(self, pipeline: ChineseAudioPipeline) -> None:
        self.pipeline = pipeline

    def synthesize(self, request: AudioRequest) -> AudioResult:
        """Return synthesized Chinese audio for the requested role."""
        if request.strict_voice and request.preset is None:
            raise ValueError("Strict voice synthesis requires an explicit preset.")
        if request.preset is not None:
            preset = voice_preset(request.preset.preset_id, "zh")
            if preset != request.preset:
                raise ValueError("Unsupported voice settings.")
            if isinstance(preset.settings, EdgeVoiceSettings):
                sound_field, path = self.pipeline.synthesize_edge(request, preset.settings.voice)
                return AudioResult(sound_field=sound_field, path=path)
        if request.role == AudioRole.WORD:
            sound_field, path = self.pipeline.synthesize_audio(
                trad=request.term or request.text,
                pinyin=request.reading,
                output_dir=request.output_dir,
                force_refresh=request.force_refresh,
                deadline_monotonic=request.deadline_monotonic,
                priority=request.priority,
                strict_voice=request.strict_voice,
            )
        elif request.role == AudioRole.SENTENCE:
            sound_field, path = self.pipeline.synthesize_sentence(
                sentence=request.text,
                term=request.term,
                pinyin=request.reading,
                output_dir=request.output_dir,
                force_refresh=request.force_refresh,
                deadline_monotonic=request.deadline_monotonic,
                priority=request.priority,
                strict_voice=request.strict_voice,
            )
        elif request.role == AudioRole.RAW:
            sound_field, path = self.pipeline.synthesize_raw(
                text=request.text,
                output_dir=request.output_dir,
                deadline_monotonic=request.deadline_monotonic,
                priority=request.priority,
                strict_voice=request.strict_voice,
            )
        else:  # pragma: no cover - defensive for future enum values
            raise ValueError(f"unsupported audio role: {request.role!r}")
        return AudioResult(sound_field=sound_field, path=path)

    def strip_html_for_tts(self, text: str) -> str:
        """Return plain text for Chinese TTS."""
        return self.pipeline.strip_html_for_tts(text)
