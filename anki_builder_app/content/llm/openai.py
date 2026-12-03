"""Chat Completions and Responses clients for vLLM and model gateways."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest, ExternalHttpResponse


class OpenAIChatClient:
    """Use the OpenAI chat API without model load or unload operations."""

    def __init__(
        self, base_url: str, api_key: str, http_client: ExternalHttpClient, *,
        provider_id: str = "vllm", api_mode: str = "chat_completions",
        sampling_profile: str = "vllm",
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("LLM base_url must be an HTTP URL without credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("LLM base_url cannot contain a query or fragment")
        if api_mode not in {"chat_completions", "responses"}:
            raise ValueError("Unsupported LLM API mode")
        if sampling_profile not in {"vllm", "provider_defaults"}:
            raise ValueError("Unsupported LLM sampling profile")
        if not provider_id.strip():
            raise ValueError("LLM provider_id is required")
        self.provider_id = provider_id
        self.api_mode = api_mode
        self.sampling_profile = sampling_profile
        self._headers = {"Content-Type": "application/json"}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self.http_client = http_client

    def text_chat(
        self, *, operation: str, model: str, messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any], timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        return self._chat(
            operation=operation, model=model, messages=messages, options=options,
            response_format=None, timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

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
        return self._chat(
            operation=operation, model=model, messages=messages, options=options,
            response_format={"type": "json_object"}, timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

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
        content = self._chat(
            operation=operation, model=model, messages=messages, options=options,
            response_format={"type": "json_schema", "json_schema": {
                "name": "result", "strict": True, "schema": dict(schema),
            }}, timeout_seconds=timeout_seconds, deadline_monotonic=deadline_monotonic,
        )
        try:
            payload = json.loads(content)
        except ValueError as exc:
            raise self._invalid_response(operation) from exc
        if not isinstance(payload, dict):
            raise self._invalid_response(operation)
        return payload

    def _chat(
        self,
        *,
        operation: str,
        model: str,
        messages: Sequence[Mapping[str, str]],
        options: Mapping[str, Any],
        response_format: Mapping[str, object] | None,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        if not model.strip():
            raise ValueError("LLM model is required")
        unknown = set(options) - {"temperature", "top_p", "top_k", "seed", "num_predict", "num_ctx"}
        if unknown:
            raise ValueError(f"Unsupported LLM sampling options: {', '.join(sorted(unknown))}")
        body: dict[str, object] = {
            "model": model, "stream": False,
        }
        if self.sampling_profile == "vllm":
            for name in ("temperature", "top_p", "top_k", "seed"):
                if name in options:
                    body[name] = options[name]
        if "num_predict" in options:
            body["max_output_tokens" if self.api_mode == "responses" else "max_tokens"] = options["num_predict"]
        if self.api_mode == "responses":
            body["input"] = list(messages)
            if response_format is not None:
                if response_format["type"] == "json_schema":
                    schema = response_format["json_schema"]
                    assert isinstance(schema, Mapping)
                    body["text"] = {"format": {"type": "json_schema", **schema}}
                else:
                    body["text"] = {"format": dict(response_format)}
        else:
            body["messages"] = list(messages)
            if response_format is not None:
                body["response_format"] = dict(response_format)
        # vLLM owns context capacity and rejects oversized prompts. Never truncate
        # a review prompt to emulate Ollama's per-request context allocation.
        response = self.http_client.execute(ExternalHttpRequest(
            provider_id=self.provider_id, operation=operation, method="POST",
            url=f"{self.base_url}/{'responses' if self.api_mode == 'responses' else 'chat/completions'}",
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic, accepted_statuses=frozenset({200}),
            headers=self._headers, json_body=body,
        ))
        try:
            if self.api_mode == "responses":
                return self._responses_text(self._responses_payload(response, operation), operation)
            payload = response.json()
            choice = payload["choices"][0]  # type: ignore[index]
            content = choice["message"]["content"]
            finished = choice.get("finish_reason") == "stop"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise self._invalid_response(operation) from exc
        if not finished or not isinstance(content, str) or not content.strip():
            raise self._invalid_response(operation)
        return content.strip()

    def _responses_payload(self, response: ExternalHttpResponse, operation: str) -> object:
        content_type = (response.header("Content-Type") or "").partition(";")[0].strip().lower()
        if content_type != "text/event-stream":
            return response.json()
        completed: object | None = None
        data: list[str] = []
        # Subscription gateways can return buffered SSE despite stream=false.
        # Only the terminal response snapshot is application output.
        for line in [*response.decode_text(encoding="utf-8").splitlines(), ""]:
            if line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            elif not line and data:
                raw = "\n".join(data)
                data.clear()
                if raw == "[DONE]":
                    if completed is None:
                        raise self._invalid_response(operation)
                    continue
                event = json.loads(raw)
                if not isinstance(event, Mapping) or completed is not None:
                    raise self._invalid_response(operation)
                event_type = event.get("type")
                if event_type in {"error", "response.failed", "response.incomplete"}:
                    raise self._invalid_response(operation)
                if event_type == "response.completed":
                    completed = event.get("response")
                    if not isinstance(completed, Mapping):
                        raise self._invalid_response(operation)
        if completed is None:
            raise self._invalid_response(operation)
        return completed

    def _responses_text(self, payload: object, operation: str) -> str:
        if (not isinstance(payload, Mapping) or payload.get("status") != "completed"
                or payload.get("error") is not None):
            raise self._invalid_response(operation)
        output = payload.get("output")
        if not isinstance(output, list):
            raise self._invalid_response(operation)
        parts: list[str] = []
        for item in output:
            if not isinstance(item, Mapping):
                raise self._invalid_response(operation)
            if item.get("type") == "reasoning":
                continue
            if item.get("type") != "message" or item.get("status") not in {None, "completed"}:
                raise self._invalid_response(operation)
            if item.get("role") != "assistant" or not isinstance(item.get("content"), list):
                raise self._invalid_response(operation)
            for block in item["content"]:
                if not isinstance(block, Mapping) or block.get("type") != "output_text" or not isinstance(block.get("text"), str):
                    raise self._invalid_response(operation)
                parts.append(block["text"])
        content = "".join(parts).strip()
        if not content:
            raise self._invalid_response(operation)
        return content

    def _invalid_response(self, operation: str) -> ExternalCallError:
        return ExternalCallError(
            provider_id=self.provider_id, operation=operation,
            kind=ExternalCallFailureKind.INVALID_RESPONSE,
            message=f"LLM {operation} returned an invalid or incomplete chat response",
            retryable=False,
        )
