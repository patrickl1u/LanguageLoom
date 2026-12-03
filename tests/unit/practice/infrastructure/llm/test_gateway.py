"""Practice uses the selected external transport and preserves safe failures."""

import json
import unittest

from anki_builder_app.practice.infrastructure.llm.gateway import GatewayPracticeProvider
from anki_builder_app.content.llm.openai import OpenAIChatClient
from anki_builder_app.external.http import ExternalHttpRequest, ExternalHttpResponse
from anki_builder_app.practice.application.ports import LLMProviderError


class HttpPort:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.requests: list[ExternalHttpRequest] = []

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        self.requests.append(request)
        return ExternalHttpResponse(200, json.dumps(self.payload).encode(), None, ())


class GatewayPracticeTests(unittest.TestCase):
    def test_standalone_provider_routes_plain_text_without_json_constraints(self) -> None:
        http = HttpPort({"choices": [{"finish_reason": "stop", "message": {"content": "Practice text."}}]})
        provider = GatewayPracticeProvider(OpenAIChatClient("https://llm.example/v1", "", http), "practice-model", 30)
        self.assertEqual(provider.generate("system prompt", "user prompt"), "Practice text.")
        request = http.requests[0]
        self.assertEqual(request.url, "https://llm.example/v1/chat/completions")
        self.assertEqual(request.json_body["model"], "practice-model")
        self.assertNotIn("response_format", request.json_body)

    def test_malformed_generation_is_a_safe_application_failure_without_retry(self) -> None:
        http = HttpPort({"status": "incomplete", "private": "sensitive card text"})
        provider = GatewayPracticeProvider(OpenAIChatClient("https://llm.example/v1", "", http, api_mode="responses"), "subscription-model", 30)
        with self.assertRaises(LLMProviderError) as raised:
            provider.generate("system prompt", "user prompt")
        self.assertNotIn("sensitive card text", str(raised.exception))
        self.assertEqual(len(http.requests), 1)
