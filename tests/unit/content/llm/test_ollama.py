"""Tests for the typed Ollama chat provider adapter."""

from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from anki_builder_app.content.llm.ollama import ExternalHttpOllamaClient
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpResponse


class OllamaTransportTests(unittest.TestCase):
    def test_posts_chat_payload_through_injected_http_client(self) -> None:
        response = _response({"message": {"content": '{"ok": true}'}})
        http_client = Mock()
        http_client.execute.return_value = response
        client = ExternalHttpOllamaClient("http://ollama.example/", http_client)

        content = client.chat(
            operation="definition",
            model="qwen3:14b",
            messages=[{"role": "user", "content": "{}"}],
            options={"temperature": 0.0},
            timeout_seconds=12,
            deadline_monotonic=42.0,
        )

        self.assertEqual(content, '{"ok": true}')
        request = http_client.execute.call_args.args[0]
        self.assertEqual(request.provider_id, "ollama")
        self.assertEqual(request.operation, "definition")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, "http://ollama.example/api/chat")
        self.assertEqual(request.timeout_seconds, 12)
        self.assertEqual(request.deadline_monotonic, 42.0)
        self.assertEqual(request.accepted_statuses, frozenset({200}))
        self.assertEqual(request.json_body["model"], "qwen3:14b")
        self.assertEqual(request.json_body["format"], "json")
        self.assertFalse(request.json_body["stream"])

    def test_requires_base_url_and_http_client(self) -> None:
        with self.assertRaisesRegex(ValueError, "base_url"):
            ExternalHttpOllamaClient(" ", Mock())
        with self.assertRaises(TypeError):
            ExternalHttpOllamaClient("http://ollama.example")  # type: ignore[call-arg]

    def test_typed_transport_failure_propagates(self) -> None:
        error = ExternalCallError(
            provider_id="ollama",
            operation="judge",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="down",
            retryable=True,
        )
        http_client = Mock()
        http_client.execute.side_effect = error

        with self.assertRaises(ExternalCallError) as raised:
            ExternalHttpOllamaClient("http://ollama.example", http_client).chat(
                operation="judge",
                model="model",
                messages=[],
                options={},
                timeout_seconds=1,
                deadline_monotonic=None,
            )

        self.assertIs(raised.exception, error)

    def test_invalid_envelopes_raise_non_retryable_typed_failure(self) -> None:
        responses = (
            _response(invalid_json=True),
            _response([]),
            _response({}),
            _response({"message": {"content": " "}}),
        )
        for response in responses:
            with self.subTest(response=response):
                http_client = Mock()
                http_client.execute.return_value = response
                client = ExternalHttpOllamaClient("http://ollama.example", http_client)

                with self.assertRaises(ExternalCallError) as raised:
                    client.chat(
                        operation="judge",
                        model="model",
                        messages=[],
                        options={},
                        timeout_seconds=1,
                        deadline_monotonic=None,
                    )

                self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)
                self.assertFalse(raised.exception.retryable)

    def test_model_identity_requires_the_exact_listed_digest(self) -> None:
        http_client = Mock()
        http_client.execute.return_value = _response(
            {"models": [{"name": "qwen3:14b", "digest": "sha256:" + "a" * 64}]}
        )
        client = ExternalHttpOllamaClient("http://ollama.example", http_client)

        identity = client.model_identity(
            "qwen3:14b", timeout_seconds=3, deadline_monotonic=7
        )

        self.assertEqual(identity.name, "qwen3:14b")
        self.assertEqual(identity.digest, "a" * 64)
        request = http_client.execute.call_args.args[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url, "http://ollama.example/api/tags")

    def test_schema_chat_disables_thinking_and_uses_exact_schema(self) -> None:
        http_client = Mock()
        http_client.execute.return_value = _response(
            {"message": {"content": '{"accepted":true}'}}
        )
        client = ExternalHttpOllamaClient("http://ollama.example", http_client)
        schema = {"type": "object", "additionalProperties": False}

        result = client.schema_chat(
            operation="review",
            model="qwen3:14b",
            messages=({"role": "user", "content": "review"},),
            schema=schema,
            options={"seed": 7},
            timeout_seconds=4,
            deadline_monotonic=9,
        )

        self.assertEqual(result, {"accepted": True})
        body = http_client.execute.call_args.args[0].json_body
        self.assertEqual(body["format"], schema)
        self.assertIs(body["think"], False)
        self.assertIs(body["stream"], False)

    def test_preload_uses_empty_chat_and_requires_explicit_load_acknowledgement(
        self,
    ) -> None:
        http_client = Mock()
        client = ExternalHttpOllamaClient("http://ollama.example", http_client)
        http_client.execute.return_value = _response(
            {
                "model": "qwen3:14b",
                "message": {"role": "assistant", "content": ""},
                "done": True,
                "done_reason": "load",
            }
        )

        client.preload(
            operation="auto_split_model_preload",
            model="qwen3:14b",
            options={"num_ctx": 12_288},
            timeout_seconds=120,
            deadline_monotonic=130,
        )

        request = http_client.execute.call_args.args[0]
        self.assertEqual(request.operation, "auto_split_model_preload")
        self.assertEqual(request.url, "http://ollama.example/api/chat")
        self.assertEqual(request.timeout_seconds, 120)
        self.assertEqual(request.deadline_monotonic, 130)
        self.assertEqual(request.json_body["model"], "qwen3:14b")
        self.assertEqual(request.json_body["messages"], [])
        self.assertEqual(request.json_body["keep_alive"], -1)
        self.assertEqual(request.json_body["options"], {"num_ctx": 12_288})

        for payload in (
            {"model": "qwen3:14b", "done": True},
            {
                "model": "other:latest",
                "done": True,
                "done_reason": "load",
            },
        ):
            with self.subTest(payload=payload):
                http_client.execute.return_value = _response(payload)
                with self.assertRaises(ExternalCallError):
                    client.preload(
                        operation="auto_split_model_preload",
                        model="qwen3:14b",
                        options={"num_ctx": 12_288},
                        timeout_seconds=120,
                        deadline_monotonic=130,
                    )

    def test_unload_requires_explicit_acknowledgement(self) -> None:
        http_client = Mock()
        client = ExternalHttpOllamaClient("http://ollama.example", http_client)
        http_client.execute.return_value = _response(
            {"done": True, "done_reason": "unload"}
        )

        client.unload(
            operation="unload",
            model="qwen3:14b",
            timeout_seconds=4,
            deadline_monotonic=9,
        )

        body = http_client.execute.call_args.args[0].json_body
        self.assertEqual(body["messages"], [])
        self.assertEqual(body["keep_alive"], 0)
        http_client.execute.return_value = _response({"done": True})
        with self.assertRaises(ExternalCallError):
            client.unload(
                operation="unload",
                model="qwen3:14b",
                timeout_seconds=4,
                deadline_monotonic=9,
            )


def _response(
    payload: object | None = None,
    *,
    invalid_json: bool = False,
) -> ExternalHttpResponse:
    body = b"invalid json" if invalid_json else json.dumps(payload).encode()
    return ExternalHttpResponse(
        status_code=200,
        body=body,
        encoding="utf-8",
        headers=(),
    )


if __name__ == "__main__":
    unittest.main()
