"""Authenticated client for the standalone IndexTTS2 and Edge speech API."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.libs.tts.priority import TtsPriority


def validate_engine_identity(value: str) -> str:
    if re.fullmatch(r"engine-v1-[0-9a-f]{64}", value) is None:
        raise ValueError("TTS engine identity must be an immutable engine-v1 digest")
    return value


@dataclass(frozen=True, slots=True)
class TtsServiceSettings:
    base_url: str
    api_key: str = field(repr=False)
    timeout_seconds: float

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("TTS service URL must be HTTP without credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("TTS service URL cannot contain a query or fragment")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("TTS service timeout must be positive and finite")


@dataclass(frozen=True, slots=True)
class SpeechAudio:
    audio: bytes
    synthesis_identity: str
    engine_identity: str


class TtsServiceClient:
    """Consume speech and provenance without mounting models or reference audio."""

    def __init__(self, settings: TtsServiceSettings, http_client: ExternalHttpClient) -> None:
        if not settings.api_key.strip():
            raise ValueError("TTS service API key is required by audio consumers")
        self.settings = settings
        self.http_client = http_client

    def engine_info(
        self, engine: str, *, deadline_monotonic: float | None = None,
    ) -> Mapping[str, object]:
        response = self.http_client.execute(self._request(
            "info", "GET", "/v1/info", deadline_monotonic=deadline_monotonic,
        ))
        try:
            payload = response.json()
            engines = payload["engines"] if isinstance(payload, dict) else None
            selected = engines.get(engine) if isinstance(engines, dict) else None
        except ValueError as exc:
            raise _invalid_response("info") from exc
        if not isinstance(selected, dict) or not isinstance(selected.get("identity"), dict):
            raise _invalid_response("info")
        if selected.get("state") != "ready":
            raise ExternalCallError(
                provider_id="tts_service", operation="info",
                kind=ExternalCallFailureKind.UNAVAILABLE,
                message="The selected speech engine is unavailable", retryable=True,
            )
        if selected["identity"].get("engine") != engine:
            raise _invalid_response("info")
        try:
            validate_engine_identity(str(selected.get("engine_identity", "")))
        except ValueError as exc:
            raise _invalid_response("info") from exc
        return selected

    def synthesize(
        self,
        *,
        engine: str,
        text: str,
        voice: str,
        role: str,
        speed: float = 1.0,
        pad_seconds: float | None = None,
        emotion_vector: tuple[float, ...] | None = None,
        instruction: str | None = None,
        term: str = "",
        reading: str = "",
        pitch_hz: int = 0,
        volume_percent: int = 0,
        seed: int | None = None,
        priority: TtsPriority = TtsPriority.INTERACTIVE,
        expected_engine_identity: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> SpeechAudio:
        body: dict[str, object] = {
            "engine": engine, "text": text, "voice": voice, "role": role,
            "speed": speed, "term": term, "reading": reading,
            "pitch_hz": pitch_hz, "volume_percent": volume_percent,
            "priority": TtsPriority(priority).value,
        }
        for name, value in (
            ("pad_seconds", pad_seconds), ("emotion_vector", emotion_vector),
            ("instruction", instruction), ("seed", seed),
            ("expected_engine_identity", (
                validate_engine_identity(expected_engine_identity)
                if expected_engine_identity is not None else None
            )),
        ):
            if value is not None:
                body[name] = value
        response = self.http_client.execute(self._request(
            "synthesize", "POST", "/v1/synthesize", body=body,
            deadline_monotonic=deadline_monotonic,
        ))
        identity = response.header("X-Synthesis-Identity") or ""
        engine_identity = response.header("X-TTS-Engine-Identity") or ""
        content_type = (response.header("Content-Type") or "").partition(";")[0].strip().lower()
        if (
            content_type != "audio/mpeg" or not response.body
            or response.header("X-TTS-Engine") != engine
            or response.header("X-TTS-Voice") != voice
            or re.fullmatch(r"[0-9a-f]{64}", identity) is None
            or re.fullmatch(r"engine-v1-[0-9a-f]{64}", engine_identity) is None
            or (expected_engine_identity is not None and engine_identity != expected_engine_identity)
        ):
            raise _invalid_response("synthesize")
        return SpeechAudio(response.body, identity, engine_identity)

    def _request(
        self, operation: str, method: str, path: str, *,
        deadline_monotonic: float | None, body: object | None = None,
    ) -> ExternalHttpRequest:
        return ExternalHttpRequest(
            provider_id="tts_service", operation=operation, method=method,
            url=f"{self.settings.base_url.rstrip('/')}{path}",
            timeout_seconds=self.settings.timeout_seconds,
            deadline_monotonic=deadline_monotonic, accepted_statuses=frozenset({200}),
            json_body=body, headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
            },
        )


def _invalid_response(operation: str) -> ExternalCallError:
    return ExternalCallError(
        provider_id="tts_service", operation=operation,
        kind=ExternalCallFailureKind.INVALID_RESPONSE,
        message=f"TTS service returned invalid {operation} output", retryable=False,
    )
