"""HTTP client for the single-owner IndexTTS worker."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.external.calls import (
    ExternalCallError,
    external_call_failure_details,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.libs.tts.indextts import (
    DEFAULT_INDEXTTS_MODEL_REPO,
    DEFAULT_INDEXTTS_MODEL_REVISION,
    DEFAULT_INDEXTTS_SOURCE_REVISION,
    index_tts_cache_identity,
    validate_immutable_revision,
    validate_emotion_vector,
)
from anki_builder_app.persistence.atomic_file import write_bytes_atomic
from anki_builder_app.libs.tts.priority import TtsBusyError, TtsPriority

logger = logging.getLogger(__name__)

PROVIDER_ID = "indextts_worker"
_DISABLED_MODES = {"0", "false", "no", "off", "disabled"}


@dataclass(frozen=True, slots=True)
class IndexTtsWorkerSettings:
    """Connection and cache-identity settings for one worker."""

    mode: str
    worker_url: str
    timeout_seconds: float
    reference_wav: Path
    model_repo: str = DEFAULT_INDEXTTS_MODEL_REPO
    model_revision: str = DEFAULT_INDEXTTS_MODEL_REVISION
    source_revision: str = DEFAULT_INDEXTTS_SOURCE_REVISION

    def __post_init__(self) -> None:
        if not self.worker_url.strip():
            raise ValueError("worker_url cannot be empty")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not self.model_repo.strip():
            raise ValueError("model_repo cannot be empty")
        validate_immutable_revision("model_revision", self.model_revision)
        validate_immutable_revision("source_revision", self.source_revision)


class IndexTtsWorkerClient:
    """Use the bounded worker without owning CUDA or model state locally."""

    def __init__(
        self,
        settings: IndexTtsWorkerSettings,
        http_client: ExternalHttpClient,
    ) -> None:
        self.settings = settings
        self.http_client = http_client

    @property
    def disabled(self) -> bool:
        return self.settings.mode.strip().casefold() in _DISABLED_MODES

    def reference_wav_path(self) -> Path:
        """Return the configured reference identity used in cache keys."""

        return self.settings.reference_wav

    def cache_identity(self) -> str:
        """Return stable cache provenance for the configured remote model."""

        return index_tts_cache_identity(
            model_repo=self.settings.model_repo,
            model_revision=self.settings.model_revision,
            source_revision=self.settings.source_revision,
            reference_wav=self.settings.reference_wav,
        )

    def load_model(self, *, edge_fallback_enabled: bool) -> object | None:
        """Ask the worker to load the model and return a readiness token."""

        if self.disabled:
            return None
        try:
            response = self.http_client.execute(
                ExternalHttpRequest(
                    provider_id=PROVIDER_ID,
                    operation="load_model",
                    method="POST",
                    url=f"{self.settings.worker_url.rstrip('/')}/v1/load",
                    timeout_seconds=self.settings.timeout_seconds,
                    accepted_statuses=frozenset({200}),
                    json_body={"edge_fallback_enabled": edge_fallback_enabled},
                    headers={"Content-Type": "application/json"},
                )
            )
        except ExternalCallError as exc:
            self._log_failure("IndexTTS worker model load failed", exc)
            return None
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("ready") is not True:
            logger.warning("IndexTTS worker returned an invalid load response")
            return None
        return self

    def synthesize_to_mp3(
        self,
        tts_input: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        log_prefix: str,
        pad_seconds: float = 0,
        edge_fallback_enabled: bool,
        emotion_vector: tuple[float, ...] | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        deadline_monotonic: float | None = None,
    ) -> bool:
        """Request MP3 bytes and publish them atomically at the caller path."""

        del ffmpeg_path
        priority = TtsPriority(priority)
        normalized_prefix = log_prefix.strip()
        if not normalized_prefix:
            raise ValueError("log_prefix cannot be empty")
        if not tts_input.strip() or self.disabled:
            return False
        request_body: dict[str, object] = {
            "text": tts_input,
            "log_prefix": normalized_prefix,
            "pad_seconds": pad_seconds,
            "edge_fallback_enabled": edge_fallback_enabled,
        }
        if emotion_vector is not None:
            request_body["emotion_vector"] = list(
                validate_emotion_vector(emotion_vector)
            )
        if priority is not TtsPriority.INTERACTIVE:
            request_body["priority"] = priority.value
        try:
            response = self.http_client.execute(
                ExternalHttpRequest(
                    provider_id=PROVIDER_ID,
                    operation="synthesize",
                    method="POST",
                    url=f"{self.settings.worker_url.rstrip('/')}/v1/synthesize",
                    timeout_seconds=self.settings.timeout_seconds,
                    deadline_monotonic=deadline_monotonic,
                    accepted_statuses=frozenset({200}),
                    json_body=request_body,
                    headers={"Content-Type": "application/json"},
                )
            )
        except ExternalCallError as exc:
            if priority is TtsPriority.BACKGROUND and exc.status_code == 429:
                raise TtsBusyError("Background synthesis was not admitted.") from None
            self._log_failure(
                f"{normalized_prefix} IndexTTS worker synthesis failed",
                exc,
            )
            return False
        content_type = response.header("Content-Type") or ""
        normalized_content_type = content_type.partition(";")[0].strip().casefold()
        if normalized_content_type != "audio/mpeg":
            logger.warning(
                "%s IndexTTS worker returned an unexpected content type",
                normalized_prefix,
            )
            return False
        body = response.body
        if not body:
            logger.warning(
                "%s IndexTTS worker returned empty audio",
                normalized_prefix,
            )
            return False
        write_bytes_atomic(out_mp3, body)
        return True

    @staticmethod
    def _log_failure(message: str, exc: ExternalCallError) -> None:
        logger.warning(message, extra=external_call_failure_details(exc))
