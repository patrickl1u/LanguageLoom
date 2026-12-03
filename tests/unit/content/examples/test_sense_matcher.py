"""Tests for explicitly configured Ollama sense matchers."""

from __future__ import annotations

import unittest

from anki_builder_app.content.examples.sense_matcher import (
    ContextualSenseRaterSettings,
    OllamaSenseMatcher,
    SenseMatcherSettings,
)
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


class SenseMatcherTests(unittest.TestCase):
    def test_matcher_requires_explicit_valid_settings(self) -> None:
        with self.assertRaises(TypeError):
            OllamaSenseMatcher()  # type: ignore[call-arg]
        with self.assertRaisesRegex(ValueError, "model"):
            SenseMatcherSettings(model="", timeout_seconds=1)
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            SenseMatcherSettings(model="model", timeout_seconds=0)

    def test_contextual_settings_validate_sampling_contract(self) -> None:
        values = {
            "model": "model",
            "timeout_seconds": 1,
        }
        for field, value in [
            ("temperature", 2.1),
            ("top_p", 1.1),
            ("top_k", 0),
            ("num_predict", 0),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                ContextualSenseRaterSettings(**(values | {field: value}))

    def test_matcher_uses_injected_client_and_parses_response(self) -> None:
        client = FakeChatClient(
            """
            {
              "decision": "accept",
              "confidence": 0.9,
              "sense_score": 0.9,
              "pos_score": 0.8,
              "usefulness_score": 0.7,
              "matched_definition_numbers": [1],
              "reason": "match"
            }
            """
        )
        matcher = OllamaSenseMatcher(
            SenseMatcherSettings(
                model="sense-model",
                timeout_seconds=7,
            ),
            client,
        )

        result = matcher.judge(
            term="term",
            simplified="",
            pos="Verb",
            pinyin="term",
            definition="definition",
            sentence="term sentence",
            source="corpus",
        )

        self.assertTrue(result.accepted)
        self.assertEqual(client.calls[0]["operation"], "sense_match")
        self.assertEqual(client.calls[0]["timeout_seconds"], 7)
        self.assertEqual(client.calls[0]["model"], "sense-model")
        self.assertIsNone(client.calls[0]["deadline_monotonic"])

    def test_matcher_classifies_invalid_model_payload(self) -> None:
        matcher = OllamaSenseMatcher(
            SenseMatcherSettings("model", 1),
            FakeChatClient("not json"),
        )

        with self.assertRaises(ExternalCallError) as raised:
            matcher.judge(
                term="term",
                simplified="",
                pos="Verb",
                pinyin="",
                definition="definition",
                sentence="sentence",
                source="source",
            )

        self.assertEqual(raised.exception.kind, ExternalCallFailureKind.INVALID_RESPONSE)
        self.assertFalse(raised.exception.retryable)


class FakeChatClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, object]] = []

    def chat(
        self,
        *,
        operation: str,
        model: str,
        messages,
        options,
        timeout_seconds: float,
        deadline_monotonic: float | None,
    ) -> str:
        self.calls.append(
            {
                "operation": operation,
                "model": model,
                "messages": list(messages),
                "options": dict(options),
                "timeout_seconds": timeout_seconds,
                "deadline_monotonic": deadline_monotonic,
            }
        )
        return self.content


if __name__ == "__main__":
    unittest.main()
