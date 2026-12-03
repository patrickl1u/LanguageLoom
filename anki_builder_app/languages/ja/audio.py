"""Japanese audio adapter backed by a configured edge_tts engine."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.models import AudioRequest, AudioResult, AudioRole
from anki_builder_app.external.calls import external_call_failure_details
from anki_builder_app.languages.ja.rendering.note_fields import raw_sentence_for_audio
from anki_builder_app.libs.tts.edge_tts import EdgeTtsEngine, EdgeTtsError

WORD_AUDIO_PAD_SECONDS = 0.6
logger = logging.getLogger(__name__)


class JapaneseAudioAdapter:
    """Route generic audio requests to Japanese TTS synthesis."""

    engine_id = "edge-ja"
    version = "3"

    def __init__(
        self,
        edge_engine: EdgeTtsEngine,
        *,
        voice: str,
        ffmpeg_path: str | None,
        cache: AudioCache,
    ) -> None:
        if not voice.strip():
            raise ValueError("voice cannot be empty")
        self.edge_engine = edge_engine
        self.voice = voice.strip()
        self.ffmpeg_path = ffmpeg_path
        self.cache = cache

    def synthesize(self, request: AudioRequest) -> AudioResult:
        """Return synthesized Japanese audio for the requested role."""

        selected_voice = request.voice.strip() or self.voice
        if request.role == AudioRole.WORD:
            text = request.reading.strip() or request.term.strip() or request.text.strip()
            sound_field, path = self._synthesize(
                text,
                request.output_dir,
                basename=self._audio_basename(
                    request,
                    selected_voice,
                    WORD_AUDIO_PAD_SECONDS,
                ),
                voice=selected_voice,
                force_refresh=request.force_refresh,
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                deadline_monotonic=request.deadline_monotonic,
            )
        elif request.role == AudioRole.SENTENCE:
            text = self.strip_html_for_tts(request.text)
            cache_request = replace(request, text=text)
            sound_field, path = self._synthesize(
                text,
                request.output_dir,
                basename=self._audio_basename(cache_request, selected_voice, 0),
                voice=selected_voice,
                force_refresh=request.force_refresh,
                pad_seconds=0,
                deadline_monotonic=request.deadline_monotonic,
            )
        elif request.role == AudioRole.RAW:
            text = request.text.strip()
            cache_request = replace(request, text=text)
            sound_field, path = self._synthesize(
                text,
                request.output_dir,
                basename=self._audio_basename(
                    cache_request,
                    selected_voice,
                    WORD_AUDIO_PAD_SECONDS,
                ),
                voice=selected_voice,
                force_refresh=request.force_refresh,
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                deadline_monotonic=request.deadline_monotonic,
            )
        else:  # pragma: no cover - defensive for future enum values
            raise ValueError(f"unsupported audio role: {request.role!r}")
        return AudioResult(sound_field=sound_field, path=path)

    def strip_html_for_tts(self, text: str) -> str:
        """Return plain Japanese text for TTS."""

        return raw_sentence_for_audio(text)

    def _audio_basename(
        self,
        request: AudioRequest,
        voice: str,
        pad_seconds: float,
    ) -> str:
        return self.cache.filename(
            replace(request, voice=voice),
            engine_id=self.engine_id,
            adapter_version=self.version,
            backend="edge",
            pad_seconds=pad_seconds,
        )

    def _synthesize(
        self,
        text: str,
        output_dir: str | Path,
        *,
        basename: str,
        voice: str,
        force_refresh: bool,
        pad_seconds: float,
        deadline_monotonic: float | None,
    ) -> tuple[str, Path | None]:
        if not text:
            return "", None

        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        path = output / basename
        if path.exists() and path.stat().st_size > 0 and not force_refresh:
            return f"[sound:{basename}]", path
        try:
            self.edge_engine.synthesize_to_mp3(
                text,
                path,
                ffmpeg_path=self.ffmpeg_path,
                pad_seconds=pad_seconds,
                voice=voice,
                log_prefix="japanese_tts",
                deadline_monotonic=deadline_monotonic,
            )
        except EdgeTtsError as exc:
            logger.warning(
                "Japanese Edge TTS synthesis failed",
                extra=external_call_failure_details(exc)
                | {"text_length": len(text), "voice": voice},
            )
            return "", None
        return f"[sound:{basename}]", path
