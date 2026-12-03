"""OpenAI-compatible protocol and failure contracts with a deterministic HTTP port."""

import json
import unittest

from anki_builder_app.content.llm.openai import OpenAIChatClient
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpRequest, ExternalHttpResponse


class HttpPort:
    def __init__(self, payload: object) -> None:
        self.response = ExternalHttpResponse(200, json.dumps(payload).encode(), None, ())
        self.requests: list[ExternalHttpRequest] = []

    def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
        self.requests.append(request)
        return self.response


def completion(content: object, finish_reason: str = "stop") -> object:
    return {"choices": [{"message": {"content": content}, "finish_reason": finish_reason}]}


class OpenAIChatClientTests(unittest.TestCase):
    def test_subscription_sse_uses_only_the_terminal_complete_snapshot(self) -> None:
        http = HttpPort({})
        events = [
            {"type": "response.created", "response": {"status": "in_progress"}},
            {"type": "response.output_text.delta", "delta": "unfinished text"},
            {"type": "response.completed", "response": {"status": "completed", "output": [
                {"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": '{"approved":true,"term":"\u94f6\u884c"}'},
                ]},
            ]}},
        ]
        body = "\r\n\r\n".join("data: " + json.dumps(event, ensure_ascii=False) for event in events) + "\r\n\r\ndata: [DONE]\r\n\r\n"
        http.response = ExternalHttpResponse(200, body.encode(), "iso-8859-1", (("Content-Type", "text/event-stream"),))
        value = OpenAIChatClient("https://gateway.example/v1", "", http, api_mode="responses",
                                 sampling_profile="provider_defaults").schema_chat(
            operation="review", model="subscription-model", messages=[], schema={}, options={},
            timeout_seconds=10, deadline_monotonic=None,
        )
        self.assertEqual(value, {"approved": True, "term": "\u94f6\u884c"})

    def test_missing_failed_or_ambiguous_terminal_sse_is_not_partial_success(self) -> None:
        terminal = {"type": "response.completed", "response": {"status": "completed", "output": []}}
        for events in (
            [{"type": "response.output_text.delta", "delta": '{"approved":true}'}],
            [{"type": "response.failed"}], [terminal, terminal],
        ):
            with self.subTest(events=events):
                http = HttpPort({})
                http.response = ExternalHttpResponse(200, "".join(
                    "data: " + json.dumps(event) + "\n\n" for event in events
                ).encode(), None, (("Content-Type", "text/event-stream"),))
                with self.assertRaises(ExternalCallError):
                    OpenAIChatClient("https://gateway.example/v1", "", http, api_mode="responses",
                                     sampling_profile="provider_defaults").chat(
                        operation="review", model="model", messages=[], options={},
                        timeout_seconds=10, deadline_monotonic=None,
                    )

    def test_subscription_responses_schema_uses_explicit_provider_defaults(self) -> None:
        http = HttpPort({"status": "completed", "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": '{"approved":true}'}]},
        ]})
        client = OpenAIChatClient(
            "https://gateway.example/v1", "key", http,
            provider_id="litellm", api_mode="responses", sampling_profile="provider_defaults",
        )
        value = client.schema_chat(
            operation="review", model="subscription-model", messages=[{"role": "user", "content": "Review."}],
            schema={"type": "object"}, options={"temperature": 0, "top_p": 0.2, "top_k": 1, "seed": 7,
                                               "num_predict": 128, "num_ctx": 8192},
            timeout_seconds=10, deadline_monotonic=50,
        )
        self.assertEqual(value, {"approved": True})
        request = http.requests[0]
        self.assertEqual(request.provider_id, "litellm")
        self.assertEqual(request.url, "https://gateway.example/v1/responses")
        self.assertEqual(request.json_body, {
            "model": "subscription-model", "stream": False, "max_output_tokens": 128,
            "input": [{"role": "user", "content": "Review."}],
            "text": {"format": {"type": "json_schema", "name": "result", "strict": True,
                                "schema": {"type": "object"}}},
        })

    def test_responses_refusal_incomplete_and_tool_results_fail_closed(self) -> None:
        responses = (
            {"status": "incomplete", "output": []},
            {"status": "completed", "output": [{"type": "reasoning"}]},
            {"status": "completed", "output": [{"type": "function_call"}]},
            {"status": "completed", "output": [{"type": "message", "role": "assistant",
                "content": [{"type": "refusal", "refusal": "declined"}]}]},
        )
        for payload in responses:
            with self.subTest(payload=payload):
                http = HttpPort(payload)
                client = OpenAIChatClient("https://gateway.example/v1", "", http,
                                          provider_id="litellm", api_mode="responses",
                                          sampling_profile="provider_defaults")
                with self.assertRaises(ExternalCallError) as raised:
                    client.chat(operation="review", model="model", messages=[], options={},
                                timeout_seconds=10, deadline_monotonic=None)
                self.assertEqual(raised.exception.provider_id, "litellm")
                self.assertFalse(raised.exception.retryable)
                self.assertEqual(len(http.requests), 1)

    def test_practice_text_does_not_request_json_output(self) -> None:
        http = HttpPort(completion("A useful practice response."))
        result = OpenAIChatClient("https://llm.example/v1", "", http).text_chat(
            operation="practice", model="model", messages=[], options={},
            timeout_seconds=10, deadline_monotonic=None,
        )
        self.assertEqual(result, "A useful practice response.")
        self.assertNotIn("response_format", http.requests[0].json_body)

    def test_structured_request_preserves_sampling_authentication_and_deadline(self) -> None:
        http = HttpPort(completion('{"approved": true}'))
        client = OpenAIChatClient("https://llm.example/v1/", "test-key", http)
        result = client.schema_chat(
            operation="review", model="served-model", messages=[{"role": "user", "content": "review"}],
            schema={"type": "object"},
            options={"temperature": 0, "top_p": 0.9, "top_k": 20, "seed": 42, "num_predict": 128, "num_ctx": 4096},
            timeout_seconds=10, deadline_monotonic=50,
        )
        self.assertEqual(result, {"approved": True})
        request = http.requests[0]
        self.assertEqual(request.url, "https://llm.example/v1/chat/completions")
        self.assertEqual(request.deadline_monotonic, 50)
        self.assertEqual(request.headers["Authorization"], "Bearer test-key")
        self.assertEqual(request.json_body, {
            "model": "served-model", "messages": [{"role": "user", "content": "review"}], "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "result", "strict": True, "schema": {"type": "object"},
            }}, "temperature": 0, "top_p": 0.9, "top_k": 20, "seed": 42, "max_tokens": 128,
        })

    def test_rejects_incomplete_or_malformed_results(self) -> None:
        for payload in ({}, [], completion(None), completion("{}", "length"), completion(" "), completion("[]")):
            with self.subTest(payload=payload):
                http = HttpPort(payload)
                with self.assertRaises(ExternalCallError):
                    OpenAIChatClient("https://llm.example/v1", "", http).schema_chat(
                        operation="review", model="model", messages=[], schema={}, options={},
                        timeout_seconds=10, deadline_monotonic=None,
                    )

    def test_unsupported_options_fail_before_request(self) -> None:
        http = HttpPort(completion("{}"))
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            OpenAIChatClient("https://llm.example/v1", "", http).chat(
                operation="review", model="model", messages=[], options={"keep_alive": -1},
                timeout_seconds=10, deadline_monotonic=None,
            )
        self.assertEqual(http.requests, [])

    def test_transport_failure_preserves_rejection_and_retry_policy(self) -> None:
        error = ExternalCallError(
            provider_id="vllm", operation="review", kind=ExternalCallFailureKind.REJECTED,
            message="Rejected", retryable=False, status_code=404,
        )

        class RejectedHttp:
            def execute(self, request: ExternalHttpRequest) -> ExternalHttpResponse:
                raise error

        with self.assertRaises(ExternalCallError) as raised:
            OpenAIChatClient("https://llm.example/v1", "", RejectedHttp()).chat(
                operation="review", model="missing", messages=[], options={},
                timeout_seconds=10, deadline_monotonic=None,
            )
        self.assertIs(raised.exception, error)

    def test_rejects_credentials_in_service_urls(self) -> None:
        for url in ("", "file:///tmp/model", "https://user:secret@llm.example/v1", "https://llm.example/v1?key=secret"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                OpenAIChatClient(url, "", HttpPort({}))
