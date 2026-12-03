"""Typed Ollama chat transport shared by content providers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import (
    ExternalHttpClient,
    ExternalHttpRequest,
    ExternalHttpResponse,
)

OLLAMA_PROVIDER_ID = "ollama"


class OllamaChatClient(Protocol):
    """Transport surface for one structured Ollama chat request."""

    def chat(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        """Return assistant content or raise a typed external-call failure."""

    def model_identity(
        self,
        model: str,
        *,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> OllamaModelIdentity: ...

    def schema_chat(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object],
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> Mapping[str, object]: ...

    def preload(
        self,
        *,
        operation: str,
        model: str,
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> None: ...

    def unload(
        self,
        *,
        operation: str,
        model: str,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class OllamaModelIdentity:
    name: str
    digest: str


class ExternalHttpOllamaClient:
    """Transport-neutral Ollama adapter over the injected HTTP port."""

    def __init__(self, base_url: str, http_client: ExternalHttpClient) -> None:
        normalized_url = base_url.strip().rstrip("/")
        if not normalized_url:
            raise ValueError("Ollama base_url is required")
        self.base_url = normalized_url
        self.http_client = http_client

    def chat(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        """Return assistant content or raise a typed external-call failure."""

        payload = self._chat_payload(
            operation=operation,
            model=model,
            messages=messages,
            response_format="json",
            options=options,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        response_message = payload.get("message")
        if not isinstance(response_message, Mapping):
            raise invalid_ollama_response(operation, "omitted the response message")
        content = str(response_message.get("content", "")).strip()
        if not content:
            raise invalid_ollama_response(operation, "returned empty assistant content")
        return content

    def model_identity(
        self,
        model: str,
        *,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> OllamaModelIdentity:
        response = self.http_client.execute(
            ExternalHttpRequest(
                provider_id=OLLAMA_PROVIDER_ID,
                operation="model_identity",
                method="GET",
                url=f"{self.base_url}/api/tags",
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
                accepted_statuses=frozenset({200}),
            )
        )
        payload = _response_object(response, "model_identity")
        models = payload.get("models")
        if not isinstance(models, list):
            raise invalid_ollama_response("model_identity", "omitted the model list")
        for value in models:
            if not isinstance(value, Mapping) or value.get("name") != model:
                continue
            digest = str(value.get("digest") or "").removeprefix("sha256:")
            if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
                raise invalid_ollama_response(
                    "model_identity", "returned an invalid model digest"
                )
            return OllamaModelIdentity(name=model, digest=digest)
        raise invalid_ollama_response("model_identity", "did not list the required model")

    def schema_chat(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object],
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> Mapping[str, object]:
        payload = self._chat_payload(
            operation=operation,
            model=model,
            messages=messages,
            response_format=dict(schema),
            options=options,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
            think=False,
        )
        message = payload.get("message")
        if not isinstance(message, Mapping):
            raise invalid_ollama_response(operation, "omitted the response message")
        content = message.get("content")
        if not isinstance(content, str):
            raise invalid_ollama_response(operation, "returned non-text content")
        try:
            decoded = json.loads(content)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                operation, "returned invalid structured content"
            ) from exc
        if not isinstance(decoded, dict):
            raise invalid_ollama_response(operation, "returned a non-object result")
        return decoded

    def preload(
        self,
        *,
        operation: str,
        model: str,
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> None:
        """Load a model without inference and retain it until explicit unload."""

        payload = self._chat_payload(
            operation=operation,
            model=model,
            messages=(),
            response_format="json",
            options=options,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
            keep_alive=-1,
        )
        if (
            payload.get("model") != model
            or payload.get("done") is not True
            or payload.get("done_reason") != "load"
        ):
            raise invalid_ollama_response(operation, "did not acknowledge model load")

    def unload(
        self,
        *,
        operation: str,
        model: str,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> None:
        payload = self._chat_payload(
            operation=operation,
            model=model,
            messages=(),
            response_format="json",
            options={},
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
            keep_alive=0,
        )
        if payload.get("done") is not True or payload.get("done_reason") != "unload":
            raise invalid_ollama_response(operation, "did not acknowledge unload")

    def _chat_payload(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        response_format: str | Mapping[str, object],
        options: Mapping[str, Any],
        timeout_seconds: float,
        deadline_monotonic: float | None,
        think: bool | None = None,
        keep_alive: int | None = None,
    ) -> Mapping[str, object]:
        body: dict[str, object] = {
            "model": model,
            "stream": False,
            "format": response_format,
            "options": dict(options),
            "messages": list(messages),
        }
        if think is not None:
            body["think"] = think
        if keep_alive is not None:
            body["keep_alive"] = keep_alive
        response = self.http_client.execute(
            ExternalHttpRequest(
                provider_id=OLLAMA_PROVIDER_ID,
                operation=operation,
                method="POST",
                url=f"{self.base_url}/api/chat",
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
                accepted_statuses=frozenset({200}),
                json_body=body,
            )
        )
        return _response_object(response, operation)


def invalid_ollama_response(
    operation: str,
    reason: str,
) -> ExternalCallError:
    """Build the canonical typed failure for invalid Ollama output."""

    return ExternalCallError(
        provider_id=OLLAMA_PROVIDER_ID,
        operation=operation,
        kind=ExternalCallFailureKind.INVALID_RESPONSE,
        message=f"Ollama {operation} {reason}",
        retryable=False,
    )


def _response_object(
    response: ExternalHttpResponse,
    operation: str,
) -> Mapping[str, object]:
    try:
        payload = response.json()
    except ValueError as exc:
        raise invalid_ollama_response(operation, "returned non-JSON output") from exc
    if not isinstance(payload, Mapping):
        raise invalid_ollama_response(operation, "returned a non-object response")
    return payload
