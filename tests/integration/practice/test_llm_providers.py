"""Integration tests for practice LLM provider HTTP contracts."""

from __future__ import annotations

import unittest

import httpx

from anki_builder_app.practice.application.ports import LLMProviderError
from anki_builder_app.practice.infrastructure.llm.llama_cpp import LlamaCppProvider
from anki_builder_app.practice.infrastructure.llm.ollama import OllamaProvider


class OllamaProviderTests(unittest.TestCase):
    def test_chat_response_is_extracted(self) -> None:
        client = httpx.Client(
            base_url="http://ollama.example",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={"message": {"content": " answer "}},
                )
            ),
        )
        provider = OllamaProvider(
            base_url="http://ollama.example",
            model="qwen",
            timeout_seconds=30,
            http_client=client,
        )

        self.assertEqual(provider.generate("sys", "user"), "answer")


class LlamaCppProviderTests(unittest.TestCase):
    def test_openai_chat_response_is_extracted(self) -> None:
        seen: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers.get("authorization")
            seen["payload"] = request.read().decode("utf-8")
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": " answer "}}]},
            )

        client = httpx.Client(
            base_url="http://llama.example/v1",
            transport=httpx.MockTransport(handler),
        )
        provider = LlamaCppProvider(
            base_url="http://llama.example/v1",
            model="gemma4-12b",
            api_key="test-key",
            timeout_seconds=30,
            http_client=client,
        )

        self.assertEqual(provider.generate("sys", "user"), "answer")
        self.assertEqual(seen["url"], "http://llama.example/v1/chat/completions")
        self.assertEqual(seen["authorization"], "Bearer test-key")
        self.assertIn('"model":"gemma4-12b"', str(seen["payload"]).replace(" ", ""))

    def test_http_error_is_wrapped(self) -> None:
        client = httpx.Client(
            base_url="http://llama.example/v1",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(503, text="warming")
            ),
        )
        provider = LlamaCppProvider(
            base_url="http://llama.example/v1",
            model="gemma4-12b",
            api_key="",
            timeout_seconds=30,
            http_client=client,
        )

        with self.assertRaisesRegex(LLMProviderError, "HTTP 503"):
            provider.generate("sys", "user")


if __name__ == "__main__":
    unittest.main()
