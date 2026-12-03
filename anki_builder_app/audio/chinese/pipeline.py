"""Chinese vocabulary and sentence audio synthesis pipeline."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.audio.cache import AudioCache
from anki_builder_app.audio.chinese.pronunciation import (
    prepare_sentence_tts_input, prepare_word_tts_input,
)
from anki_builder_app.audio.models import AudioRequest, AudioRole
from anki_builder_app.audio.voices import CHINESE_INDEX_VOICE, IndexVoiceSettings
from anki_builder_app.external.calls import external_call_failure_details
from anki_builder_app.languages.chinese import text as chinese_text
from anki_builder_app.libs.tts import ffmpeg as convert_audio
from anki_builder_app.libs.tts.edge_tts import EdgeTtsEngine, EdgeTtsError
from anki_builder_app.libs.tts.priority import TtsPriority
from anki_builder_app.libs.tts.indextts import (
    IndexTtsBackend,
    emotion_vector_fingerprint,
)


WORD_AUDIO_PAD_SECONDS = 0.6
ENGINE_ID = "indextts-edge"
EDGE_CACHE_VERSION = "2"
assert isinstance(CHINESE_INDEX_VOICE.settings, IndexVoiceSettings)
CHINESE_EMOTION_VECTOR = CHINESE_INDEX_VOICE.settings.emotion_vector
INDEXTTS_CACHE_VERSION = (
    "3-emotion-" + emotion_vector_fingerprint(CHINESE_EMOTION_VECTOR)
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChineseTtsSettings:
    """Configured Chinese fallback policy and executable paths."""

    edge_fallback_enabled: bool
    sentence_edge_fallback_enabled: bool
    edge_voice: str
    ffmpeg_path: str | None

    def __post_init__(self) -> None:
        if not self.edge_voice.strip():
            raise ValueError("edge_voice cannot be empty")


class ChineseAudioPipeline:
    """Synthesize Chinese audio through IndexTTS with an optional Edge fallback."""

    def __init__(
        self,
        index_engine: IndexTtsBackend,
        edge_engine: EdgeTtsEngine,
        settings: ChineseTtsSettings,
        cache: AudioCache,
    ) -> None:
        self.index_engine = index_engine
        self.edge_engine = edge_engine
        self.settings = settings
        self.cache = cache
        self.fallback_status_logged = False
        self.provenance_status_logged = False

    def load_model(self) -> object | None:
        """Load and return the configured IndexTTS model if available."""

        return self.index_engine.load_model(
            edge_fallback_enabled=self.settings.edge_fallback_enabled,
        )

    def synthesize_raw(
        self,
        text: str,
        output_dir: str | Path = "media",
        *,
        deadline_monotonic: float | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        strict_voice: bool = False,
    ) -> tuple[str, Path | None]:
        """Synthesize raw text without pinyin alignment or script conversion."""

        if not text.strip():
            return "", None

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        request = AudioRequest(language_id="zh", role=AudioRole.RAW, text=text.strip())
        indextts_voice = self._available_indextts_voice()
        if indextts_voice is not None:
            indextts_basename = self.audio_basename(
                request,
                backend="indextts",
                voice=indextts_voice,
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            indextts_path = output_path / indextts_basename
            if indextts_path.exists() and indextts_path.stat().st_size > 0:
                return convert_audio.sound_tag(indextts_basename), indextts_path

            print(f"  [chinese_tts] synthesize_raw characters={len(text)}", flush=True)
            if self.index_engine.synthesize_to_mp3(
                text,
                indextts_path,
                ffmpeg_path=self.settings.ffmpeg_path,
                log_prefix="chinese_tts",
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                edge_fallback_enabled=self.settings.edge_fallback_enabled and not strict_voice,
                emotion_vector=CHINESE_EMOTION_VECTOR,
                priority=priority,
                deadline_monotonic=deadline_monotonic,
            ):
                return convert_audio.sound_tag(indextts_basename), indextts_path

        if strict_voice or not self.settings.edge_fallback_enabled:
            self.mark_fallback_disabled()
            return "", None

        edge_basename = self.audio_basename(
            request,
            backend="edge",
            voice=self.settings.edge_voice,
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
        )
        edge_path = output_path / edge_basename
        if edge_path.exists() and edge_path.stat().st_size > 0:
            return convert_audio.sound_tag(edge_basename), edge_path

        print("  [chinese_tts] synthesize_raw fallback to edge_tts", flush=True)
        if self._synthesize_with_edge(
            text,
            edge_path,
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
            deadline_monotonic=deadline_monotonic,
        ):
            return convert_audio.sound_tag(edge_basename), edge_path
        return "", None

    def synthesize_audio(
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
        """Synthesize word audio for one Chinese vocabulary item."""

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        request = AudioRequest(language_id="zh", role=AudioRole.WORD, term=trad, reading=pinyin)
        indextts_voice = self._available_indextts_voice()
        if indextts_voice is not None:
            indextts_basename = self.audio_basename(
                request,
                backend="indextts",
                voice=indextts_voice,
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            indextts_path = output_path / indextts_basename

            print(
                f"  [cache] {indextts_basename} exists={indextts_path.exists()} "
                f"force={force_refresh}"
            )
            if (
                indextts_path.exists()
                and indextts_path.stat().st_size > 0
                and not force_refresh
            ):
                return convert_audio.sound_tag(indextts_basename), indextts_path
            if force_refresh and indextts_path.exists():
                indextts_path.unlink(missing_ok=True)

            print(f"  [chinese_tts] synthesizing word characters={len(trad)}", flush=True)
            tts_input = (
                prepare_word_tts_input(trad, pinyin)
                if priority == TtsPriority.BACKGROUND else build_tts_input(trad, pinyin)
            )
            if self.index_engine.synthesize_to_mp3(
                tts_input,
                indextts_path,
                ffmpeg_path=self.settings.ffmpeg_path,
                log_prefix="chinese_tts",
                pad_seconds=WORD_AUDIO_PAD_SECONDS,
                edge_fallback_enabled=self.settings.edge_fallback_enabled and not strict_voice,
                emotion_vector=CHINESE_EMOTION_VECTOR,
                priority=priority,
                deadline_monotonic=deadline_monotonic,
            ):
                return convert_audio.sound_tag(indextts_basename), indextts_path

        if strict_voice or not self.settings.edge_fallback_enabled:
            self.mark_fallback_disabled()
            return "", None

        edge_basename = self.audio_basename(
            request,
            backend="edge",
            voice=self.settings.edge_voice,
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
        )
        edge_path = output_path / edge_basename
        if edge_path.exists() and edge_path.stat().st_size > 0 and not force_refresh:
            return convert_audio.sound_tag(edge_basename), edge_path
        print(f"  [chinese_tts] falling back to edge_tts characters={len(trad)}", flush=True)
        if self._synthesize_with_edge(
            trad,
            edge_path,
            pad_seconds=WORD_AUDIO_PAD_SECONDS,
            deadline_monotonic=deadline_monotonic,
        ):
            return convert_audio.sound_tag(edge_basename), edge_path
        return "", None

    def synthesize_sentence(
        self,
        sentence: str,
        term: str = "",
        pinyin: str = "",
        output_dir: str | Path = "media/sentences",
        force_refresh: bool = False,
        *,
        deadline_monotonic: float | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        strict_voice: bool = False,
    ) -> tuple[str, Path | None]:
        """Synthesize audio for one Chinese example sentence."""

        if not sentence.strip():
            return "", None

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        request = AudioRequest(
            language_id="zh",
            role=AudioRole.SENTENCE,
            text=sentence,
            term=term,
            reading=pinyin,
        )
        indextts_voice = self._available_indextts_voice()
        if indextts_voice is not None:
            indextts_basename = self.audio_basename(
                request,
                backend="indextts",
                voice=indextts_voice,
                pad_seconds=0,
                adapter_version=INDEXTTS_CACHE_VERSION,
            )
            indextts_path = output_path / indextts_basename

            if (
                indextts_path.exists()
                and indextts_path.stat().st_size > 0
                and not force_refresh
            ):
                print(
                    f"  [chinese_tts] sentence cache hit: {indextts_basename}",
                    flush=True,
                )
                return convert_audio.sound_tag(indextts_basename), indextts_path
            if force_refresh and indextts_path.exists():
                indextts_path.unlink(missing_ok=True)

            tts_input = (
                prepare_sentence_tts_input(sentence, term, pinyin)
                if priority == TtsPriority.BACKGROUND else build_sentence_tts_input(sentence, term, pinyin)
            )
            print(f"  [chinese_tts] sentence TTS characters={len(tts_input)}", flush=True)
            if self.index_engine.synthesize_to_mp3(
                tts_input,
                indextts_path,
                ffmpeg_path=self.settings.ffmpeg_path,
                log_prefix="chinese_tts",
                pad_seconds=0,
                edge_fallback_enabled=(
                    self.settings.edge_fallback_enabled
                    and self.settings.sentence_edge_fallback_enabled
                    and not strict_voice
                ),
                emotion_vector=CHINESE_EMOTION_VECTOR,
                priority=priority,
                deadline_monotonic=deadline_monotonic,
            ):
                return convert_audio.sound_tag(indextts_basename), indextts_path

        if not (
            self.settings.edge_fallback_enabled
            and self.settings.sentence_edge_fallback_enabled
            and not strict_voice
        ):
            logger.warning(
                "Chinese sentence IndexTTS unavailable; sentence Edge TTS "
                "fallback is disabled to preserve the configured emotion contract",
                extra={"sentence_length": len(sentence)},
            )
            return "", None

        logger.warning(
            "Chinese sentence IndexTTS unavailable; configured Edge TTS fallback "
            "cannot preserve the IndexTTS emotion vector",
            extra={"sentence_length": len(sentence)},
        )
        edge_basename = self.audio_basename(
            request,
            backend="edge",
            voice=self.settings.edge_voice,
            pad_seconds=0,
        )
        edge_path = output_path / edge_basename
        if edge_path.exists() and edge_path.stat().st_size > 0 and not force_refresh:
            return convert_audio.sound_tag(edge_basename), edge_path
        print(
            f"  [chinese_tts] sentence fallback to edge_tts characters={len(sentence)}",
            flush=True,
        )
        if self._synthesize_with_edge(
            sentence,
            edge_path,
            pad_seconds=0,
            deadline_monotonic=deadline_monotonic,
        ):
            return convert_audio.sound_tag(edge_basename), edge_path
        return "", None

    def synthesize_edge(self, request: AudioRequest, voice: str) -> tuple[str, Path | None]:
        """Explicit Edge selection is not subject to IndexTTS fallback policy."""

        text = (request.term or request.text) if request.role == AudioRole.WORD else request.text
        if not text.strip():
            return "", None
        pad_seconds = 0.0 if request.role == AudioRole.SENTENCE else WORD_AUDIO_PAD_SECONDS
        # Match the existing fallback request shape to retain its cache lineage.
        cache_request = AudioRequest(
            language_id="zh", role=request.role,
            text=("" if request.role == AudioRole.WORD else
                  text.strip() if request.role == AudioRole.RAW else text),
            term=(text if request.role == AudioRole.WORD else request.term),
            reading=request.reading,
        )
        basename = self.audio_basename(
            cache_request, backend="edge", voice=voice, pad_seconds=pad_seconds,
        )
        output_path = Path(request.output_dir) / basename
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.is_file() and output_path.stat().st_size > 0 and not request.force_refresh:
            return convert_audio.sound_tag(basename), output_path
        if self._synthesize_with_edge(
            text, output_path, voice=voice, pad_seconds=pad_seconds,
            deadline_monotonic=request.deadline_monotonic,
        ):
            return convert_audio.sound_tag(basename), output_path
        return "", None

    def _synthesize_with_edge(
        self,
        text: str,
        output_path: Path,
        *,
        pad_seconds: float,
        deadline_monotonic: float | None,
        voice: str | None = None,
    ) -> bool:
        """Run the configured fallback and report only expected provider failures."""

        try:
            self.edge_engine.synthesize_to_mp3(
                text,
                output_path,
                ffmpeg_path=self.settings.ffmpeg_path,
                pad_seconds=pad_seconds,
                voice=voice or self.settings.edge_voice,
                deadline_monotonic=deadline_monotonic,
            )
        except EdgeTtsError as exc:
            logger.warning(
                "Chinese Edge TTS synthesis failed voice=%s kind=%s retryable=%s",
                voice or self.settings.edge_voice, exc.kind.value, exc.retryable,
                extra=external_call_failure_details(exc)
                | {
                    "text_length": len(text),
                    "voice": voice or self.settings.edge_voice,
                },
            )
            return False
        return True

    def audio_basename(
        self,
        request: AudioRequest,
        *,
        backend: str,
        voice: str,
        pad_seconds: float,
        adapter_version: str = EDGE_CACHE_VERSION,
    ) -> str:
        """Return the deterministic cache filename for one backend request."""

        return self.cache.filename(
            AudioRequest(
                language_id=request.language_id,
                role=request.role,
                text=request.text,
                term=request.term,
                reading=request.reading,
                voice=voice,
            ),
            engine_id=ENGINE_ID,
            adapter_version=adapter_version,
            backend=backend,
            pad_seconds=pad_seconds,
        )

    def indextts_voice(self) -> str:
        """Return complete IndexTTS model and reference provenance for caches."""

        return self.index_engine.cache_identity()

    def _available_indextts_voice(self) -> str | None:
        """Return cache provenance, or skip an unusable configured voice."""

        try:
            return self.indextts_voice()
        except (OSError, ValueError) as exc:
            if not self.provenance_status_logged:
                logger.warning(
                    "IndexTTS cache provenance is unavailable; skipping IndexTTS",
                    extra={"failure_type": type(exc).__name__},
                )
                self.provenance_status_logged = True
            return None

    def mark_fallback_disabled(self) -> None:
        """Log the disabled Edge fallback once for this pipeline."""

        if not self.fallback_status_logged:
            print("[chinese_tts] edge_tts fallback disabled.", flush=True)
            self.fallback_status_logged = True

    @staticmethod
    def strip_html_for_tts(text: str) -> str:
        """Return plain Chinese text for TTS."""

        return chinese_text.strip_html_for_tts(text)


def build_tts_input(trad: str, correct_pinyin: str) -> str:
    """Return Chinese TTS input with pinyin hints where needed."""

    if not chinese_text.contains_cjk(trad):
        return trad
    from anki_builder_app.languages.chinese import tones

    return tones.build_word_tts_input(trad, correct_pinyin)


def build_sentence_tts_input(sentence: str, term: str, correct_pinyin: str) -> str:
    """Return Chinese sentence TTS input with a term-level pinyin hint."""

    from anki_builder_app.languages.chinese import tones

    return tones.build_sentence_tts_input(sentence, term, correct_pinyin)
