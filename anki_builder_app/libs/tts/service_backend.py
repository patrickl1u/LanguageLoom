"""Application audio boundary for an independently owned IndexTTS service."""

from __future__ import annotations

import logging
from pathlib import Path

from anki_builder_app.external.calls import ExternalCallError, external_call_failure_details
from anki_builder_app.libs.tts.indextts import validate_emotion_vector
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority
from anki_builder_app.libs.tts.service import TtsServiceClient, validate_engine_identity
from anki_builder_app.persistence.atomic_file import write_bytes_atomic


logger = logging.getLogger(__name__)


class IndexTtsServiceBackend:
    """Publish only audio from the pinned service engine; never load a model."""

    def __init__(self, client: TtsServiceClient, *, engine_identity: str, mode: str) -> None:
        self.client = client
        self.engine_identity = validate_engine_identity(engine_identity)
        self.disabled = mode.strip().casefold() in {"0", "false", "no", "off", "disabled"}

    def cache_identity(self) -> str:
        """Use pinned remote provenance without model files or a metadata request."""

        if self.disabled:
            raise ValueError("IndexTTS service is disabled")
        return "tts-service-" + self.engine_identity

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        """Check remote readiness without changing shared model lifecycle."""

        del edge_fallback_enabled
        if self.disabled:
            return None
        try:
            info = self.client.engine_info("indextts2")
        except ExternalCallError as exc:
            logger.warning("TTS service readiness failed", extra=external_call_failure_details(exc))
            return None
        return self if info["engine_identity"] == self.engine_identity else None

    def synthesize_to_mp3(
        self, tts_input: str, out_mp3: Path, *, ffmpeg_path: str | None,
        log_prefix: str, pad_seconds: float = 0, edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        deadline_monotonic: float | None = None,
    ) -> bool:
        """Send prepared text once and atomically publish provenance-checked MP3."""

        del ffmpeg_path, edge_fallback_enabled
        if not log_prefix.strip():
            raise ValueError("log_prefix cannot be empty")
        if self.disabled or not tts_input.strip():
            return False
        priority = TtsPriority(priority)
        vector = validate_emotion_vector(emotion_vector) if emotion_vector is not None else None
        try:
            audio = self.client.synthesize(
                engine="indextts2", text=tts_input, voice="configured", role="raw",
                pad_seconds=pad_seconds, emotion_vector=vector, priority=priority,
                expected_engine_identity=self.engine_identity,
                deadline_monotonic=deadline_monotonic,
            )
        except ExternalCallError as exc:
            if priority is TtsPriority.BACKGROUND and exc.status_code == 429:
                raise TtsBusyError("Background synthesis was not admitted.") from None
            logger.warning("TTS service synthesis failed", extra=external_call_failure_details(exc))
            return False
        write_bytes_atomic(out_mp3, audio.audio)
        return True
