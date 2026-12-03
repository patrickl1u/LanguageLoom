"""Ollama practice LLM provider."""

from __future__ import annotations

from typing import Any

import httpx

from anki_builder_app.practice.application.ports import LLMProviderError, PracticeLLMProvider


class OllamaProvider(PracticeLLMProvider):
    """Generate practice responses through Ollama's chat API."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        if http_client is None:
            self._client = httpx.Client(base_url=self.base_url, timeout=self.timeout_seconds)
            self._owns_client = True
        else:
            self._client = http_client
            self._owns_client = False

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text from Ollama."""
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = self._client.post("/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise LLMProviderError(f"Ollama request timed out after {self.timeout_seconds}s") from exc
        except httpx.RequestError as exc:
            raise LLMProviderError(f"Ollama network error: {exc}") from exc

        if response.status_code != 200:
            raise LLMProviderError(f"Ollama returned HTTP {response.status_code}: {response.text[:300]}")

        try:
            data = response.json()
            text = str(data["message"]["content"]).strip()
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMProviderError(f"Ollama response shape was unexpected: {exc}") from exc
        if not text:
            raise LLMProviderError("Ollama returned an empty practice response")
        return text

    def close(self) -> None:
        """Close the owned HTTP client, if any."""
        if self._owns_client:
            self._client.close()
