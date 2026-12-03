"""Tests for local Ollama sense fallback enrichment."""

from __future__ import annotations

from tests.helpers.canonical_users import canonical_user_adapters

import tempfile
import time
import unittest
from pathlib import Path

from anki_builder_app.configuration.runtime import BotConfig, load_app_config
from anki_builder_app.content.llm.sense_fallback.cache import (
    SenseFallbackCacheRegistry,
)
from anki_builder_app.content.llm.sense_fallback.models import (
    ExampleGenerationResult,
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    LlmDefinitionTask,
    LlmExampleTask,
    LlmFallbackSense,
    SenseFallbackConfig,
)
from anki_builder_app.content.llm.sense_fallback.ports import (
    SenseFallbackEnrichmentProvider,
)
from anki_builder_app.content.llm.sense_fallback.prompts import (
    generator_user_prompt,
    judge_user_prompt,
    task_prompt_payload,
)
from anki_builder_app.content.llm.sense_fallback.service import (
    CachedSenseFallbackEnrichmentProvider,
    create_ollama_sense_fallback_service,
)
from anki_builder_app.composition import DiscordRequestContext, create_app_container
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind


class SenseFallbackPromptTests(unittest.TestCase):
    def test_generated_example_field_identity_uses_llm_source_and_flag(self) -> None:
        self.assertEqual(LLM_GENERATED_EXAMPLE_SOURCE, "llm")
        self.assertEqual(LLM_GENERATED_EXAMPLE_FLAG, "LLM-generated")

    def test_task_payload_includes_identity_siblings_examples_and_variants(self) -> None:
        config = _config(cache_path=Path("cache.json"))
        task = _example_task()

        payload = task_prompt_payload(task, config)

        self.assertEqual(payload["profile_id"], "profile-a")
        self.assertEqual(payload["language_pack_id"], "chinese")
        self.assertEqual(payload["card_template_id"], "chinese-vocab-v1")
        self.assertEqual(payload["target"]["script_variants"], ["\u8a8d\u540c", "\u8ba4\u540c"])
        self.assertEqual(payload["target"]["sense_index"], 2)
        self.assertEqual(payload["sibling_senses"][0]["sense_index"], 1)
        self.assertEqual(payload["current_example"]["source"], "corpus")
        self.assertEqual(payload["rejected_example"]["zh"], "\u4ed6\u8a8d\u540c\u9019\u500b\u770b\u6cd5\u3002")

        generation_prompt = generator_user_prompt(task, candidate_count=3, config=config)
        self.assertIn("Generate 3 Mandarin sentence candidates", generation_prompt)
        self.assertIn("Avoid every sibling sense", generation_prompt)
        self.assertIn("\u5167\u5377\u72c0\u614b/\u5185\u5377\u72b6\u6001", generation_prompt)

        judge_prompt = judge_user_prompt(
            task,
            ExampleGenerationResult(status="ok"),
            config=config,
        )
        self.assertIn("Generated examples are never corpus evidence", judge_prompt)
        self.assertIn("llm_review_candidate", judge_prompt)


class SenseFallbackProviderTests(unittest.TestCase):
    def test_generate_and_judge_examples_can_use_separate_models(self) -> None:
        client = FakeChatClient(
            [
                """
                {
                  "candidates": [
                    {
                      "zh": "\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002",
                      "rationale": "uses the verb sense of agreeing",
                      "register": "modern"
                    }
                  ],
                  "notes": "ok"
                }
                """,
                """
                {
                  "row_decision": "llm_review_candidate",
                  "row_reason": "natural verb usage",
                  "suggested_search_cues": ["\u8a8d\u540c \u5224\u65b7"],
                  "candidates": [
                    {
                      "zh": "\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002",
                      "decision": "review_candidate",
                      "sense_match_score": 0.95,
                      "pos_match_score": 0.9,
                      "naturalness_score": 0.9,
                      "study_value_score": 0.8,
                      "ambiguity_score": 0.1,
                      "reason": "clear predicate use"
                    }
                  ]
                }
                """,
            ]
        )
        service = create_ollama_sense_fallback_service(
            _config(
                cache_path=Path(self.temp_dir.name) / "cache.json",
                example_generation_model="qwen3:32b",
                example_judge_model="qwen3:14b",
            ),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=client,
        )

        generation = service.generate_examples(_example_task(), candidate_count=1)
        judgement = service.judge_examples(_example_task(), generation)

        self.assertEqual(generation.status, "ok")
        self.assertEqual(generation.source, LLM_GENERATED_EXAMPLE_SOURCE)
        self.assertEqual(generation.flag, LLM_GENERATED_EXAMPLE_FLAG)
        self.assertEqual(generation.candidates[0].zh, "\u6211\u4e0d\u8a8d\u540c\u4ed6\u7684\u5224\u65b7\u3002")
        self.assertEqual(judgement.row_decision, "llm_review_candidate")
        self.assertEqual(judgement.review_candidates[0].decision, "review_candidate")

        self.assertEqual(len(client.calls), 2)
        first_call = client.calls[0]
        judge_call = client.calls[1]
        self.assertEqual(first_call["model"], "qwen3:32b")
        self.assertEqual(judge_call["model"], "qwen3:14b")
        self.assertEqual(
            first_call["options"],
            {
                "temperature": 0.0,
                "top_p": 0.2,
                "top_k": 1,
                "seed": 7,
                "num_ctx": 8192,
                "num_predict": 1024,
            },
        )
        self.assertTrue(first_call["messages"][1]["content"].startswith("/no_think\n"))
        self.assertTrue(judge_call["messages"][1]["content"].startswith("/no_think\n"))

    def test_generate_definition_strips_qwen_think_block(self) -> None:
        client = FakeChatClient(
            [
                """
                <think>{"definition": "wrong"}</think>
                {"definition": "to identify with; to approve of", "confidence": 0.82, "notes": "separable"}
                """
            ]
        )
        service = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "cache.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=client,
        )

        result = service.generate_definition(_definition_task())

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.definition, "to identify with; to approve of")
        self.assertEqual(result.confidence, 0.82)

    def test_cache_hit_avoids_second_model_call(self) -> None:
        client = FakeChatClient(
            [
                """
                {"definition": "to approve of", "confidence": 0.9, "notes": ""}
                """
            ]
        )
        service = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "cache.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=client,
        )

        first = service.generate_definition(_definition_task())
        second = service.generate_definition(_definition_task())

        self.assertEqual(first.status, "ok")
        self.assertFalse(first.cached)
        self.assertEqual(second.status, "ok")
        self.assertTrue(second.cached)
        self.assertEqual(second.definition, "to approve of")
        self.assertEqual(len(client.calls), 1)

    def test_cache_key_includes_profile_operation_model_options_and_sibling_context(self) -> None:
        base = _config(cache_path=Path("cache.json"))
        service = create_ollama_sense_fallback_service(
            base,
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        )
        task = _example_task()
        payload = task_prompt_payload(task, base)

        same = service.cache_key("example_generation", {**payload, "candidate_count": 4})
        different_model = create_ollama_sense_fallback_service(
            _config(cache_path=Path("cache.json"), example_generation_model="qwen3:32b"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        ).cache_key("example_generation", {**payload, "candidate_count": 4})
        different_judge_model = create_ollama_sense_fallback_service(
            _config(cache_path=Path("cache.json"), example_judge_model="qwen3:8b"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        ).cache_key("example_judgement", {**payload, "generated_candidates": []})
        same_judge_with_generation_change = create_ollama_sense_fallback_service(
            _config(cache_path=Path("cache.json"), example_generation_model="qwen3:32b"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        ).cache_key("example_judgement", {**payload, "generated_candidates": []})
        different_profile = create_ollama_sense_fallback_service(
            _config(cache_path=Path("cache.json"), profile_id="profile-b"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        ).cache_key("example_generation", {**task_prompt_payload(task, _config(cache_path=Path("cache.json"), profile_id="profile-b")), "candidate_count": 4})
        different_sibling = service.cache_key(
            "example_generation",
            {
                **task_prompt_payload(
                    LlmExampleTask(
                        term=task.term,
                        primary=task.primary,
                        secondary=task.secondary,
                        part_of_speech=task.part_of_speech,
                        sense_index=task.sense_index,
                        definition=task.definition,
                        sibling_senses=(LlmFallbackSense(1, "approval"),),
                    ),
                    base,
                ),
                "candidate_count": 4,
            },
        )

        self.assertEqual(same, service.cache_key("example_generation", {**payload, "candidate_count": 4}))
        self.assertNotEqual(same, different_model)
        self.assertNotEqual(service.cache_key("example_judgement", {**payload, "generated_candidates": []}), different_judge_model)
        self.assertEqual(service.cache_key("example_judgement", {**payload, "generated_candidates": []}), same_judge_with_generation_change)
        self.assertNotEqual(same, different_profile)
        self.assertNotEqual(same, different_sibling)

    def test_disabled_budget_and_transport_errors_return_structured_results(self) -> None:
        disabled = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "disabled.json", enabled=False),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        )
        self.assertEqual(disabled.generate_examples(_example_task()).status, "disabled")

        skipped = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "skipped.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([]),
        )
        self.assertEqual(skipped.generate_examples(_example_task(), deadline_monotonic=time.monotonic() - 1).status, "skipped_budget")

        failing = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "error.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient([], error=RuntimeError("ollama down")),
        )
        result = failing.generate_examples(_example_task())

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_type, "RuntimeError")
        self.assertIn("ollama down", result.error)

    def test_active_deadline_reaches_transport_and_typed_failure_is_logged(self) -> None:
        deadline = time.monotonic() + 10
        client = FakeChatClient(
            [],
            error=ExternalCallError(
                provider_id="ollama",
                operation="sense_fallback_generation",
                kind=ExternalCallFailureKind.TIMEOUT,
                message="timed out",
                retryable=True,
            ),
        )
        logger = ListLogger()
        service = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "typed-error.json"),
            logger,
            cache_registry=self.cache_registry,
            client=client,
        )

        result = service.generate_examples(
            _example_task(),
            deadline_monotonic=deadline,
        )

        self.assertEqual(client.calls[0]["deadline_monotonic"], deadline)
        self.assertEqual(result.failure_kind, "timeout")
        self.assertTrue(result.retryable)
        event = logger.events[0]
        self.assertEqual(event["event_type"], "provider.sense_fallback.failed")
        self.assertEqual(event["details"]["failure_kind"], "timeout")
        self.assertTrue(event["details"]["retryable"])

    def test_malformed_model_json_returns_structured_error(self) -> None:
        service = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "malformed.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=FakeChatClient(["not json"]),
        )

        result = service.generate_examples(_example_task())

        self.assertEqual(result.status, "error")
        self.assertEqual(result.error_type, "ExternalCallError")
        self.assertEqual(result.failure_kind, "invalid_response")
        self.assertFalse(result.retryable)
        self.assertIn("invalid example-generation payload", result.error)

    def test_rejected_judgement_has_no_review_candidates_or_corpus_source(self) -> None:
        client = FakeChatClient(
            [
                """
                {
                  "row_decision": "no_good_llm_candidate",
                  "row_reason": "all examples are noun-like",
                  "suggested_search_cues": ["\u8a8d\u540c \u52d5\u8a5e"],
                  "candidates": [
                    {
                      "zh": "\u4ed6\u5f88\u6709\u8a8d\u540c\u611f\u3002",
                      "decision": "reject",
                      "sense_match_score": 0.2,
                      "pos_match_score": 0.1,
                      "naturalness_score": 0.8,
                      "study_value_score": 0.1,
                      "ambiguity_score": 0.9,
                      "reason": "nominal phrase, not target verb"
                    }
                  ]
                }
                """,
            ]
        )
        service = create_ollama_sense_fallback_service(
            _config(cache_path=Path(self.temp_dir.name) / "judge.json"),
            ListLogger(),
            cache_registry=self.cache_registry,
            client=client,
        )
        generation = ExampleGenerationResult(
            status="ok",
            candidates=(),
            source=LLM_GENERATED_EXAMPLE_SOURCE,
            flag=LLM_GENERATED_EXAMPLE_FLAG,
        )

        judgement = service.judge_examples(_example_task(), generation)

        self.assertEqual(judgement.row_decision, "no_good_llm_candidate")
        self.assertEqual(judgement.source, LLM_GENERATED_EXAMPLE_SOURCE)
        self.assertEqual(judgement.flag, LLM_GENERATED_EXAMPLE_FLAG)
        self.assertEqual(judgement.review_candidates, ())

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cache_registry = SenseFallbackCacheRegistry()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()


class SenseFallbackCacheRegistryTests(unittest.TestCase):
    def test_registry_canonicalizes_paths_and_shares_repository_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            registry = SenseFallbackCacheRegistry()
            first = registry.repository(root / "cache.json")
            same = registry.repository(root / "." / "cache.json")
            different = registry.repository(root / "other.json")

            first.put("entry", {"status": "ok"})

            self.assertIs(first, same)
            self.assertIsNot(first, different)
            self.assertEqual(same.lookup("entry"), (True, {"status": "ok"}))


class SenseFallbackDITests(unittest.TestCase):
    def test_di_exposes_profile_scoped_ollama_fallback_provider(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            app_config = load_app_config(
                values={
                    "ANKI_BUILDER_RUNTIME_DIR": temp_dir,
                    "SENSE_FALLBACK_OLLAMA_MODEL": "qwen3:14b",
                    "SENSE_FALLBACK_EXAMPLE_GENERATION_MODEL": "qwen3:32b",
                    "SENSE_FALLBACK_EXAMPLE_JUDGE_MODEL": "qwen3:8b",
                    "SENSE_FALLBACK_EXAMPLE_JUDGE_THINKING": "false",
                    "SENSE_FALLBACK_NUM_PREDICT": "256",
                },
                bot_config=_bot_config(),
            )
            canonical_user_adapters(
                app_config.paths.runtime_root / "profiles.sqlite3"
            )
            container = create_app_container(app_config)
            try:
                with container({DiscordRequestContext: DiscordRequestContext(user_id=123)}) as request:
                    provider = request.get(SenseFallbackEnrichmentProvider)
                with container({DiscordRequestContext: DiscordRequestContext(user_id=123)}) as request:
                    second_provider = request.get(SenseFallbackEnrichmentProvider)
            finally:
                container.close()

        self.assertIsInstance(provider, CachedSenseFallbackEnrichmentProvider)
        self.assertEqual(provider.config.model, "qwen3:14b")
        self.assertEqual(provider.config.example_generation_model, "qwen3:32b")
        self.assertEqual(provider.config.example_judge_model, "qwen3:8b")
        self.assertEqual(provider.config.provider_id, "ollama")
        self.assertFalse(provider.config.example_judge_thinking)
        self.assertEqual(provider.config.num_predict, 256)
        assert isinstance(second_provider, CachedSenseFallbackEnrichmentProvider)
        self.assertIs(provider.cache, second_provider.cache)
        self.assertEqual(
            provider.config.cache_path,
            Path(temp_dir)
            / "profiles"
            / "default-chinese"
            / "chinese"
            / "chinese-vocab-v1"
            / "cache"
            / "sense_fallback_cache.json",
        )


class FakeChatClient:
    def __init__(self, responses: list[str], *, error: Exception | None = None) -> None:
        self.responses = list(responses)
        self.error = error
        self.calls: list[dict] = []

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
        if not self.responses:
            raise RuntimeError("no fake response queued")
        return self.responses.pop(0)


class ListLogger:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def record(self, event_type: str, *, context, details=None) -> None:
        self.events.append({"event_type": event_type, "context": context, "details": dict(details or {})})


def _config(
    *,
    cache_path: Path,
    enabled: bool = True,
    model: str = "qwen3:14b",
    example_generation_model: str = "",
    example_judge_model: str = "",
    profile_id: str = "profile-a",
) -> SenseFallbackConfig:
    return SenseFallbackConfig(
        enabled=enabled,
        model=model,
        timeout_seconds=30,
        cache_path=cache_path,
        cache_version="test",
        profile_id=profile_id,
        language_pack_id="chinese",
        card_template_id="chinese-vocab-v1",
        provider_id="ollama",
        thinking=False,
        example_generation_model=example_generation_model,
        example_judge_model=example_judge_model,
        example_judge_thinking=False,
    )


def _definition_task() -> LlmDefinitionTask:
    task = _example_task()
    return LlmDefinitionTask(
        term=task.term,
        primary=task.primary,
        secondary=task.secondary,
        part_of_speech=task.part_of_speech,
        pronunciation=task.pronunciation,
        sibling_senses=task.sibling_senses,
    )


def _example_task() -> LlmExampleTask:
    return LlmExampleTask(
        term="\u8a8d\u540c",
        primary="\u8a8d\u540c",
        secondary="\u8ba4\u540c",
        part_of_speech="Verb",
        pronunciation="ren4 tong2",
        sense_index=2,
        definition="to identify with; to approve of",
        sibling_senses=(
            LlmFallbackSense(1, "approval; consensus as a noun"),
            LlmFallbackSense(3, "identity or identification as a noun"),
        ),
        current_example="\u4ed6\u5011\u5c0d\u65b9\u6848\u6709\u8a8d\u540c\u3002",
        current_example_source="corpus",
        rejected_example="\u4ed6\u8a8d\u540c\u9019\u500b\u770b\u6cd5\u3002",
        rejected_example_source="manual",
        notes="avoid noun-only examples",
    )


def _bot_config() -> BotConfig:
    return BotConfig(
        discord_bot_token="",
        anki_connect_url="http://127.0.0.1:8765",
        anki_connect_timeout_seconds=60.0,
        anki_deck_name="Chinese::Default",
        anki_model_name="Chinese JSON Vocab+++",
        discord_guild_id="",
        max_terms_per_command=25,
        image_map_path="data/images/image_map.json",
        auto_add_channels={"flashcard-adder"},
        auto_translate_channels={"translate"},
        deepl_api_key="",
        anki_dry_run=True,
    )


if __name__ == "__main__":
    unittest.main()
