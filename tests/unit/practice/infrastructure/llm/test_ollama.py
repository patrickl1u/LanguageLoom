"""Tests for the Ollama practice LLM provider."""

from __future__ import annotations

import unittest

import httpx

from anki_builder_app.practice.application.ports import LLMProviderError
from anki_builder_app.practice.infrastructure.llm.ollama import OllamaProvider


class OllamaProviderTests(unittest.TestCase):
    def test_generate_posts_chat_payload_and_extracts_content(self) -> None:
        client = _RecordingClient(
            _Response(200, {"message": {"content": "  answer  "}}),
        )
        provider = OllamaProvider(base_url="http://ollama/", model="qwen", timeout_seconds=3, http_client=client)

        text = provider.generate("system", "user")

        self.assertEqual(text, "answer")
        self.assertEqual(client.calls[0][0], "/api/chat")
        self.assertEqual(client.calls[0][1]["model"], "qwen")
        self.assertFalse(client.calls[0][1]["stream"])
        self.assertEqual(client.calls[0][1]["messages"][0]["role"], "system")

    def test_generate_wraps_timeout(self) -> None:
        provider = OllamaProvider(
            base_url="http://ollama",
            model="qwen",
            timeout_seconds=3,
            http_client=_RaisingClient(httpx.TimeoutException("slow")),
        )

        with self.assertRaisesRegex(LLMProviderError, "timed out"):
            provider.generate("system", "user")

    def test_generate_rejects_empty_content(self) -> None:
        provider = OllamaProvider(
            base_url="http://ollama",
            model="qwen",
            timeout_seconds=3,
            http_client=_RecordingClient(_Response(200, {"message": {"content": "  "}})),
        )

        with self.assertRaisesRegex(LLMProviderError, "empty"):
            provider.generate("system", "user")


class _Response:
    def __init__(self, status_code: int, data: dict) -> None:
        self.status_code = status_code
        self._data = data
        self.text = str(data)

    def json(self) -> dict:
        return self._data


class _RecordingClient:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.calls: list[tuple[str, dict]] = []

    def post(self, path: str, *, json: dict, **kwargs):
        del kwargs
        self.calls.append((path, json))
        return self.response


class _RaisingClient:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def post(self, *args, **kwargs):
        del args, kwargs
        raise self.exc


if __name__ == "__main__":
    unittest.main()
