"""Language-neutral Edge TTS provider boundary."""

from __future__ import annotations

import asyncio
import math
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import aiohttp
import edge_tts
from edge_tts import communicate as edge_communicate
from edge_tts import exceptions as edge_exceptions
from edge_tts.constants import TRUSTED_CLIENT_TOKEN

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
    resolve_external_call_timeout,
)
from anki_builder_app.external.http import is_retryable_http_status
from anki_builder_app.libs.tts.ffmpeg import transcode_to_mp3


DEFAULT_CHINESE_VOICE = "zh-TW-HsiaoChenNeural"
DEFAULT_JAPANESE_VOICE = "ja-JP-NanamiNeural"
EDGE_TTS_PROVIDER_ID = "edge_tts"
EDGE_TTS_OPERATION = "synthesize"


@dataclass(frozen=True, slots=True)
class EdgeTtsSettings:
    """Explicit network timeout for Edge TTS synthesis."""

    timeout_seconds: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive and finite")


class EdgeTtsError(ExternalCallError):
    """Typed failure raised by the Edge TTS provider boundary."""


class EdgeTtsClient(Protocol):
    """Asynchronous transport used by the Edge TTS engine."""

    async def save(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        transport_timeout_seconds: float,
    ) -> None:
        """Synthesize one text payload to ``path``."""
        ...


class EdgeTtsLibraryClient:
    """Adapter for the installed ``edge_tts`` package."""

    def __init__(self) -> None:
        # edge-tts 7.2.8 still uses the retired synthesis endpoint (HTTP 403).
        # Apply upstream PR #491's endpoint fix when this injected client is
        # constructed. Keep it process-wide; restoring it after a request would
        # race concurrent synthesis. Remove with the fixed upstream release.
        # https://github.com/rany2/edge-tts/pull/491
        edge_communicate.WSS_URL = (
            "wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1"
            f"?Ocp-Apim-Subscription-Key={TRUSTED_CLIENT_TOKEN}"
        )

    async def save(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        transport_timeout_seconds: float,
    ) -> None:
        """Synthesize through ``edge_tts`` with explicit socket timeouts."""

        socket_timeout = max(1, math.ceil(transport_timeout_seconds))
        try:
            communicator = edge_tts.Communicate(
                text=text,
                voice=voice,
                connect_timeout=socket_timeout,
                receive_timeout=socket_timeout,
            )
            await communicator.save(str(path))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            classified = classify_edge_tts_exception(exc)
            if classified is None:
                raise
            raise classified from exc


class EdgeTtsEngine:
    """Synthesize audio with one configured and injected Edge TTS client."""

    def __init__(self, settings: EdgeTtsSettings, client: EdgeTtsClient) -> None:
        self.settings = settings
        self.client = client

    async def synthesize_async(
        self,
        text: str,
        path: Path,
        *,
        voice: str,
        deadline_monotonic: float | None = None,
    ) -> None:
        """Synthesize text while enforcing the configured or caller timeout."""

        cleaned_text = text.strip()
        cleaned_voice = voice.strip()
        if not cleaned_text:
            raise ValueError("text cannot be empty")
        if not cleaned_voice:
            raise ValueError("voice cannot be empty")

        try:
            timeout = resolve_external_call_timeout(
                self.settings.timeout_seconds,
                provider_id=EDGE_TTS_PROVIDER_ID,
                operation=EDGE_TTS_OPERATION,
                deadline_monotonic=deadline_monotonic,
            )
        except ExternalCallError as exc:
            raise _edge_error_from_external(exc) from exc
        deadline_limited = (
            deadline_monotonic is not None
            and timeout < self.settings.timeout_seconds
        )
        try:
            await asyncio.wait_for(
                self.client.save(
                    cleaned_text,
                    path,
                    voice=cleaned_voice,
                    transport_timeout_seconds=timeout,
                ),
                timeout=timeout,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise EdgeTtsError(
                provider_id=EDGE_TTS_PROVIDER_ID,
                operation=EDGE_TTS_OPERATION,
                kind=(
                    ExternalCallFailureKind.CANCELLED
                    if deadline_limited
                    else ExternalCallFailureKind.TIMEOUT
                ),
                message=(
                    "Edge TTS synthesis exceeded the caller deadline"
                    if deadline_limited
                    else f"Edge TTS synthesis timed out after {timeout:g} seconds"
                ),
                retryable=not deadline_limited,
            ) from exc

        try:
            resolve_external_call_timeout(
                self.settings.timeout_seconds,
                provider_id=EDGE_TTS_PROVIDER_ID,
                operation=EDGE_TTS_OPERATION,
                deadline_monotonic=deadline_monotonic,
            )
        except ExternalCallError as exc:
            raise _edge_error_from_external(exc) from exc
        if not path.exists() or path.stat().st_size <= 0:
            raise EdgeTtsError(
                provider_id=EDGE_TTS_PROVIDER_ID,
                operation=EDGE_TTS_OPERATION,
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message="Edge TTS synthesis returned no audio",
                retryable=False,
            )

    def synthesize_to_mp3(
        self,
        text: str,
        out_mp3: Path,
        *,
        ffmpeg_path: str | None,
        voice: str,
        pad_seconds: float = 0,
        log_prefix: str = "chinese_tts",
        deadline_monotonic: float | None = None,
    ) -> None:
        """Synthesize and atomically publish one MP3 file."""

        destination = Path(out_mp3)
        destination.parent.mkdir(parents=True, exist_ok=True)
        source_path: Path | None = None
        staged_path: Path | None = None
        try:
            source_descriptor, source_name = tempfile.mkstemp(suffix=".mp3")
            os.close(source_descriptor)
            source_path = Path(source_name)
            staged_descriptor, staged_name = tempfile.mkstemp(
                prefix=f".{destination.name}.",
                suffix=".mp3",
                dir=destination.parent,
            )
            os.close(staged_descriptor)
            staged_path = Path(staged_name)

            asyncio.run(
                self.synthesize_async(
                    text,
                    source_path,
                    voice=voice,
                    deadline_monotonic=deadline_monotonic,
                )
            )
            if not transcode_to_mp3(
                source_path,
                staged_path,
                ffmpeg_path=ffmpeg_path,
                pad_seconds=pad_seconds,
                log_prefix=log_prefix,
            ):
                shutil.copy2(source_path, staged_path)
            if staged_path.stat().st_size <= 0:
                raise EdgeTtsError(
                    provider_id=EDGE_TTS_PROVIDER_ID,
                    operation=EDGE_TTS_OPERATION,
                    kind=ExternalCallFailureKind.INVALID_RESPONSE,
                    message="Edge TTS produced an empty MP3",
                    retryable=False,
                )
            with staged_path.open("rb") as staged_file:
                os.fsync(staged_file.fileno())
            os.replace(staged_path, destination)
        finally:
            if source_path is not None:
                source_path.unlink(missing_ok=True)
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)


def classify_edge_tts_exception(exc: Exception) -> EdgeTtsError | None:
    """Map known Edge and aiohttp failures to the shared provider contract."""

    if isinstance(exc, aiohttp.ServerTimeoutError):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.TIMEOUT,
            message="Edge TTS transport timed out",
            retryable=True,
        )
    if isinstance(exc, aiohttp.ClientResponseError):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.REJECTED,
            message=f"Edge TTS returned HTTP {exc.status}",
            retryable=is_retryable_http_status(exc.status),
            status_code=exc.status,
        )
    if isinstance(exc, aiohttp.ClientConnectionError):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="Edge TTS could not reach the configured service",
            retryable=True,
        )
    if isinstance(
        exc,
        (
            edge_exceptions.NoAudioReceived,
            edge_exceptions.UnexpectedResponse,
            edge_exceptions.UnknownResponse,
        ),
    ):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message="Edge TTS returned an invalid audio response",
            retryable=False,
        )
    if isinstance(
        exc,
        (
            edge_exceptions.WebSocketError,
            edge_exceptions.SkewAdjustmentError,
            edge_exceptions.EdgeTTSException,
            aiohttp.ClientError,
        ),
    ):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.TRANSPORT,
            message="Edge TTS transport failed",
            retryable=True,
        )
    if isinstance(exc, (TypeError, ValueError)):
        return EdgeTtsError(
            provider_id=EDGE_TTS_PROVIDER_ID,
            operation=EDGE_TTS_OPERATION,
            kind=ExternalCallFailureKind.REJECTED,
            message="Edge TTS rejected the synthesis request",
            retryable=False,
        )
    return None


def _edge_error_from_external(exc: ExternalCallError) -> EdgeTtsError:
    return EdgeTtsError(
        provider_id=exc.provider_id,
        operation=exc.operation,
        kind=exc.kind,
        message=str(exc),
        retryable=exc.retryable,
        status_code=exc.status_code,
    )
