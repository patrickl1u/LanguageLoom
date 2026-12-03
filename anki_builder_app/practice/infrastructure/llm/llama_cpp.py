"""llama.cpp practice LLM provider."""

from __future__ import annotations

from typing import Any

import httpx

from anki_builder_app.practice.application.ports import LLMProviderError, PracticeLLMProvider


class LlamaCppProvider(PracticeLLMProvider):
    """Generate practice responses through llama.cpp's OpenAI-compatible API."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str,
        timeout_seconds: float,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        if http_client is None:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout_seconds,
                headers=self._build_headers(),
            )
            self._owns_client = True
        else:
            self._client = http_client
            self._owns_client = False

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        """Return generated text from llama.cpp."""
        payload: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = self._client.post("/chat/completions", json=payload, headers=self._build_headers())
        except httpx.TimeoutException as exc:
            raise LLMProviderError(f"llama.cpp request timed out after {self.timeout_seconds}s") from exc
        except httpx.RequestError as exc:
            raise LLMProviderError(f"llama.cpp network error: {exc}") from exc

        if response.status_code != 200:
            raise LLMProviderError(f"llama.cpp returned HTTP {response.status_code}: {response.text[:300]}")

        try:
            data = response.json()
            text = str(data["choices"][0]["message"]["content"]).strip()
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMProviderError(f"llama.cpp response shape was unexpected: {exc}") from exc
        if not text:
            raise LLMProviderError("llama.cpp returned an empty practice response")
        return text

    def close(self) -> None:
        """Close the owned HTTP client, if any."""
        if self._owns_client:
            self._client.close()

    def _build_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers
