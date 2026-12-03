"""Tests for the llama.cpp practice LLM provider."""

from __future__ import annotations

import unittest

from anki_builder_app.practice.application.ports import LLMProviderError
from anki_builder_app.practice.infrastructure.llm.llama_cpp import LlamaCppProvider


class LlamaCppProviderTests(unittest.TestCase):
    def test_generate_posts_openai_payload_with_auth_header(self) -> None:
        client = _RecordingClient(_Response(200, {"choices": [{"message": {"content": " ok "}}]}))
        provider = LlamaCppProvider(
            base_url="http://llama/",
            model="gemma",
            api_key="secret",
            timeout_seconds=3,
            http_client=client,
        )

        text = provider.generate("system", "user")

        self.assertEqual(text, "ok")
        self.assertEqual(client.calls[0]["path"], "/chat/completions")
        self.assertEqual(client.calls[0]["json"]["model"], "gemma")
        self.assertEqual(client.calls[0]["headers"]["Authorization"], "Bearer secret")

    def test_generate_reports_bad_response_shape(self) -> None:
        provider = LlamaCppProvider(
            base_url="http://llama/",
            model="gemma",
            api_key="",
            timeout_seconds=3,
            http_client=_RecordingClient(_Response(200, {"choices": []})),
        )

        with self.assertRaisesRegex(LLMProviderError, "response shape"):
            provider.generate("system", "user")

    def test_generate_rejects_a_structurally_valid_empty_response(self) -> None:
        client = _RecordingClient(
            _Response(200, {"choices": [{"message": {"content": " \n "}}]})
        )
        provider = LlamaCppProvider(
            base_url="http://llama/",
            model="gemma",
            api_key="",
            timeout_seconds=3,
            http_client=client,
        )

        with self.assertRaisesRegex(LLMProviderError, "empty practice response"):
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
        self.calls: list[dict] = []

    def post(self, path: str, *, json: dict, headers: dict):
        self.calls.append({"path": path, "json": json, "headers": headers})
        return self.response


if __name__ == "__main__":
    unittest.main()
