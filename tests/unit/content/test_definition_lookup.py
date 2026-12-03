"""Tests for evidence-backed definition lookup helpers."""

from __future__ import annotations

import unittest

from anki_builder_app.content.definition_lookup import (
    DefinitionOverride,
    DefinitionEvidenceSentence,
    ZhwikiDefinitionLookupConfig,
    ZhwikiDefinitionLookupProvider,
    _parse_definition_lookup_response,
    normalize_definition_override,
    normalize_definition_overrides,
)
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.observability.provider_events import ProviderEventContext


class DefinitionLookupTests(unittest.TestCase):
    """Verify definition synthesis response parsing."""

    def test_normalize_definition_override_cleans_user_entered_metadata(self) -> None:
        normalized = normalize_definition_override(
            DefinitionOverride(
                "  first   sense  \n\n second sense ",
                source="  ",
                part_of_speech=" proper   noun ",
                definition_flag=" LLM   reviewed ",
            )
        )

        self.assertEqual(normalized.definition, "first sense\nsecond sense")
        self.assertEqual(normalized.source, "custom")
        self.assertEqual(normalized.part_of_speech, "proper noun")
        self.assertEqual(normalized.definition_flag, "LLM reviewed")

    def test_normalize_definition_overrides_discards_empty_definitions(self) -> None:
        normalized = normalize_definition_overrides(
            {
                "keep": DefinitionOverride(" usable ", source=" manual "),
                "drop": DefinitionOverride(" \n "),
            }
        )

        self.assertEqual(normalized, {"keep": DefinitionOverride("usable", source="manual")})

    def test_parse_response_strips_thinking_and_bounds_indices(self) -> None:
        evidence = (
            DefinitionEvidenceSentence(
                index=1,
                lookup_term="\u721b\u5c3e\u5a03",
                zh="\u6210\u5c31\u672a\u5982\u9810\u671f\u7684\u5b69\u5b50\u88ab\u7a31\u70ba\u721b\u5c3e\u5a03\u3002",
                translation="",
                source="zhwiki",
                source_id="zhwiki",
                ref="zhwiki:1",
                score=100.0,
                example_source="corpus",
                example_flag="zhwiki",
            ),
        )

        result = _parse_definition_lookup_response(
            """
            <think>unsupported scratchpad</think>
            ```json
            {
              "decision": "accept",
              "definition_en": "A slang term for children whose prospects fall short of expectations.",
              "part_of_speech": "Noun",
              "register": "slang",
              "confidence": 1.2,
              "evidence_sentence_indices": [1, 99],
              "useful_example_indices": [1, 1],
              "search_cues": ["\u721b\u5c3e\u5a03"],
              "reason": "The evidence states the term is used for underachieving children."
            }
            ```
            """,
            evidence,
            fallback_search_cues=("\u70c2\u5c3e\u5a03",),
        )

        self.assertEqual(result.status, "ok")
        self.assertTrue(result.has_definition)
        self.assertEqual(result.confidence, 1.0)
        self.assertEqual(result.evidence_sentence_indices, (1,))
        self.assertEqual(result.useful_example_indices, (1,))
        self.assertEqual(result.search_cues, ("\u721b\u5c3e\u5a03",))

    def test_lookup_propagates_deadline_and_logs_success(self) -> None:
        logger = RecordingLogger()
        client = FakeChatClient(
            """
            {
              "decision": "accept",
              "definition_en": "a reviewed definition",
              "confidence": 0.9,
              "evidence_sentence_indices": [1]
            }
            """
        )
        provider = _provider(_config(), client, logger=logger)
        result = provider.lookup(
            term="target",
            primary="target",
            secondary="",
            part_of_speech="Noun",
            lookup_terms=("target",),
            deadline_monotonic=42.0,
        )

        self.assertTrue(result.has_definition)
        self.assertEqual(client.calls[0]["operation"], "definition_lookup")
        self.assertEqual(client.calls[0]["deadline_monotonic"], 42.0)
        self.assertEqual(logger.events[0]["event_type"], "provider.definition_lookup.completed")
        self.assertEqual(logger.events[0]["details"]["status"], "ok")

    def test_lookup_preserves_typed_failure_metadata_and_logs_it(self) -> None:
        logger = RecordingLogger()
        error = ExternalCallError(
            provider_id="ollama",
            operation="definition_lookup",
            kind=ExternalCallFailureKind.TIMEOUT,
            message="timed out",
            retryable=True,
        )
        provider = _provider(_config(), FakeChatClient(error=error), logger=logger)

        result = provider.lookup(
            term="target",
            primary="target",
            secondary="",
            part_of_speech="Noun",
            lookup_terms=("target",),
        )

        self.assertEqual(result.status, "error")
        self.assertEqual(result.failure_kind, "timeout")
        self.assertTrue(result.retryable)
        event = logger.events[0]
        self.assertEqual(event["event_type"], "provider.definition_lookup.failed")
        self.assertEqual(event["details"]["failure_kind"], "timeout")
        self.assertTrue(event["details"]["retryable"])

    def test_lookup_classifies_invalid_model_payload(self) -> None:
        provider = _provider(_config(), FakeChatClient("not json"))

        result = provider.lookup(
            term="target",
            primary="target",
            secondary="",
            part_of_speech="Noun",
            lookup_terms=("target",),
        )

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_type, "ExternalCallError")
        self.assertEqual(result.failure_kind, "invalid_response")
        self.assertFalse(result.retryable)


class FakeChatClient:
    def __init__(self, content: str = "", *, error: Exception | None = None) -> None:
        self.content = content
        self.error = error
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
        if self.error is not None:
            raise self.error
        return self.content


class RecordingLogger:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    def record(self, event_type: str, *, context, details=None) -> None:
        self.events.append(
            {
                "event_type": event_type,
                "context": context,
                "details": dict(details or {}),
            }
        )


def _config() -> ZhwikiDefinitionLookupConfig:
    return ZhwikiDefinitionLookupConfig(
        enabled=True,
        model="model",
    )


def _evidence() -> DefinitionEvidenceSentence:
    return DefinitionEvidenceSentence(
        index=1,
        lookup_term="target",
        zh="target sentence",
        translation="translation",
        source="zhwiki",
        source_id="zhwiki",
        ref="zhwiki:1",
        score=10.0,
        example_source="corpus",
        example_flag="zhwiki",
    )


def _provider(
    config: ZhwikiDefinitionLookupConfig,
    client,
    *,
    logger: RecordingLogger | None = None,
) -> ZhwikiDefinitionLookupProvider:
    return ZhwikiDefinitionLookupProvider(
        config,
        FakeEvidenceProvider((_evidence(),)),
        client,
        logger or RecordingLogger(),
        ProviderEventContext(
            profile_id="profile",
            language_pack_id="chinese",
            card_template_id="template",
            provider_id="ollama",
        ),
    )


class FakeEvidenceProvider:
    def __init__(self, evidence: tuple[DefinitionEvidenceSentence, ...]) -> None:
        self.evidence = evidence
        self.calls: list[tuple[tuple[str, ...], int, int]] = []

    def collect(
        self,
        terms,
        *,
        limit: int,
        candidate_limit: int,
    ) -> tuple[DefinitionEvidenceSentence, ...]:
        self.calls.append((tuple(terms), limit, candidate_limit))
        return self.evidence


if __name__ == "__main__":
    unittest.main()
