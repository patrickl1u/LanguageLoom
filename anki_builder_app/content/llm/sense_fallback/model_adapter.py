"""Ollama adapter for uncached sense-fallback model operations."""

from __future__ import annotations

from typing import Any

from anki_builder_app.content.llm.ollama import (
    OllamaChatClient,
    invalid_ollama_response,
)

from .models import (
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmDefinitionTask,
    LlmExampleTask,
    SenseFallbackConfig,
)
from .parsing import (
    parse_definition_response,
    parse_generation_response,
    parse_judgement_response,
)
from .prompts import (
    definition_system_prompt,
    definition_user_prompt,
    generator_system_prompt,
    generator_user_prompt,
    judge_system_prompt,
    judge_user_prompt,
)


class OllamaSenseFallbackModelProvider:
    """Generate and judge fallback definitions/examples using local Ollama."""

    def __init__(
        self,
        client: OllamaChatClient,
        config: SenseFallbackConfig,
    ) -> None:
        self.client = client
        self.config = config

    def generate_definition(
        self,
        task: LlmDefinitionTask,
        *,
        deadline_monotonic: float | None,
    ) -> DefinitionFallbackResult:
        """Generate one fallback definition with the configured model."""

        content = self.client.chat(
            operation="sense_fallback_definition",
            model=operation_model(self.config, "definition"),
            messages=[
                {
                    "role": "system",
                    "content": definition_system_prompt(),
                },
                {
                    "role": "user",
                    "content": (
                        thinking_prefix(self.config, "definition")
                        + definition_user_prompt(task, self.config)
                    ),
                },
            ],
            options=ollama_options(self.config),
            timeout_seconds=self.config.timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        try:
            return parse_definition_response(content)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                "sense_fallback_definition",
                "returned an invalid definition payload",
            ) from exc

    def generate_examples(
        self,
        task: LlmExampleTask,
        *,
        candidate_count: int,
        deadline_monotonic: float | None,
    ) -> ExampleGenerationResult:
        """Generate Mandarin example candidates with the configured model."""

        content = self.client.chat(
            operation="sense_fallback_generation",
            model=operation_model(self.config, "example_generation"),
            messages=[
                {
                    "role": "system",
                    "content": generator_system_prompt(),
                },
                {
                    "role": "user",
                    "content": (
                        thinking_prefix(
                            self.config,
                            "example_generation",
                        )
                        + generator_user_prompt(
                            task,
                            candidate_count=candidate_count,
                            config=self.config,
                        )
                    ),
                },
            ],
            options=ollama_options(self.config),
            timeout_seconds=self.config.timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        try:
            return parse_generation_response(content)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                "sense_fallback_generation",
                "returned an invalid example-generation payload",
            ) from exc

    def judge_examples(
        self,
        task: LlmExampleTask,
        generation: ExampleGenerationResult,
        *,
        deadline_monotonic: float | None,
    ) -> ExampleJudgementResult:
        """Judge generated candidates with the configured model."""

        content = self.client.chat(
            operation="sense_fallback_judgement",
            model=operation_model(self.config, "example_judgement"),
            messages=[
                {
                    "role": "system",
                    "content": judge_system_prompt(),
                },
                {
                    "role": "user",
                    "content": (
                        thinking_prefix(
                            self.config,
                            "example_judgement",
                        )
                        + judge_user_prompt(
                            task,
                            generation,
                            config=self.config,
                        )
                    ),
                },
            ],
            options=ollama_options(self.config),
            timeout_seconds=self.config.timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )
        try:
            return parse_judgement_response(content)
        except (TypeError, ValueError) as exc:
            raise invalid_ollama_response(
                "sense_fallback_judgement",
                "returned an invalid example-judgement payload",
            ) from exc


def ollama_options(config: SenseFallbackConfig) -> dict[str, Any]:
    """Build deterministic Ollama inference options."""

    return {
        "temperature": config.temperature,
        "top_p": config.top_p,
        "top_k": config.top_k,
        "seed": config.seed,
        "num_ctx": config.num_ctx,
        "num_predict": config.num_predict,
    }


def operation_model(
    config: SenseFallbackConfig,
    operation: str,
) -> str:
    """Resolve an operation-specific model override."""

    if operation == "definition":
        return config.definition_model or config.model
    if operation == "example_generation":
        return config.example_generation_model or config.model
    if operation == "example_judgement":
        return config.example_judge_model or config.model
    return config.model


def operation_thinking(
    config: SenseFallbackConfig,
    operation: str,
) -> bool:
    """Resolve an operation-specific thinking override."""

    if operation == "definition" and config.definition_thinking is not None:
        return config.definition_thinking
    if (
        operation == "example_generation"
        and config.example_generation_thinking is not None
    ):
        return config.example_generation_thinking
    if (
        operation == "example_judgement"
        and config.example_judge_thinking is not None
    ):
        return config.example_judge_thinking
    return config.thinking


def thinking_prefix(
    config: SenseFallbackConfig,
    operation: str,
) -> str:
    """Disable Qwen thinking explicitly when configured off."""

    if operation_thinking(config, operation):
        return ""
    if "qwen3" in operation_model(config, operation).casefold():
        return "/no_think\n"
    return ""
