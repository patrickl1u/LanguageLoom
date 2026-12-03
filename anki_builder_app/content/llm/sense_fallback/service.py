"""Cached orchestration for sense-fallback enrichment."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from anki_builder_app.content.llm.ollama import OllamaChatClient
from anki_builder_app.external.calls import (
    ExternalCallError,
    external_call_failure_details,
)
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
    elapsed_ms,
)

from .cache import (
    JsonSenseFallbackCacheRepository,
    SenseFallbackCacheRegistry,
    definition_from_cache,
    definition_to_cache,
    generation_from_cache,
    generation_to_cache,
    judgement_from_cache,
    judgement_to_cache,
    with_cache_metadata,
)
from .model_adapter import (
    OllamaSenseFallbackModelProvider,
    operation_model,
    operation_thinking,
)
from .models import (
    DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
    FallbackResultT,
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmDefinitionTask,
    LlmExampleTask,
    SenseFallbackConfig,
)
from .ports import SenseFallbackModelProvider
from .prompts import (
    definition_task_prompt_payload,
    task_prompt_payload,
)


class CachedSenseFallbackEnrichmentProvider:
    """Profile-scoped cached fallback provider with diagnostics."""

    def __init__(
        self,
        provider: SenseFallbackModelProvider | None,
        cache: JsonSenseFallbackCacheRepository,
        config: SenseFallbackConfig,
        logger: ProviderEventSink,
    ) -> None:
        self.provider = provider
        self.cache = cache
        self.config = config
        self.logger = logger

    def generate_definition(
        self,
        task: LlmDefinitionTask,
        *,
        deadline_monotonic: float | None = None,
    ) -> DefinitionFallbackResult:
        """Return a cached or generated definition fallback."""

        return self._run_cached(
            operation="definition",
            task_payload=definition_task_prompt_payload(
                task,
                self.config,
            ),
            deadline_monotonic=deadline_monotonic,
            miss=lambda: self._require_provider().generate_definition(
                task,
                deadline_monotonic=deadline_monotonic,
            ),
            from_cache=definition_from_cache,
            to_cache=definition_to_cache,
            result_factory=DefinitionFallbackResult,
        )

    def generate_examples(
        self,
        task: LlmExampleTask,
        *,
        candidate_count: int = DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
        deadline_monotonic: float | None = None,
    ) -> ExampleGenerationResult:
        """Return cached or generated fallback example candidates."""

        return self._run_cached(
            operation="example_generation",
            task_payload={
                **task_prompt_payload(task, self.config),
                "candidate_count": candidate_count,
            },
            deadline_monotonic=deadline_monotonic,
            miss=lambda: self._require_provider().generate_examples(
                task,
                candidate_count=candidate_count,
                deadline_monotonic=deadline_monotonic,
            ),
            from_cache=generation_from_cache,
            to_cache=generation_to_cache,
            result_factory=ExampleGenerationResult,
        )

    def judge_examples(
        self,
        task: LlmExampleTask,
        generation: ExampleGenerationResult,
        *,
        deadline_monotonic: float | None = None,
    ) -> ExampleJudgementResult:
        """Return cached or generated strict judge decisions."""

        return self._run_cached(
            operation="example_judgement",
            task_payload={
                **task_prompt_payload(task, self.config),
                "generated_candidates": [
                    asdict(candidate)
                    for candidate in generation.candidates
                ],
                "generation_notes": generation.notes,
            },
            deadline_monotonic=deadline_monotonic,
            miss=lambda: self._require_provider().judge_examples(
                task,
                generation,
                deadline_monotonic=deadline_monotonic,
            ),
            from_cache=judgement_from_cache,
            to_cache=judgement_to_cache,
            result_factory=ExampleJudgementResult,
        )

    def cache_key(
        self,
        operation: str,
        task_payload: Mapping[str, Any],
    ) -> str:
        """Return a stable cache key for one fallback operation."""

        payload = {
            "cache_version": self.config.cache_version,
            "prompt_version": self.config.prompt_version,
            "provider_id": self.config.provider_id,
            "operation": operation,
            "model": operation_model(self.config, operation),
            "profile_id": self.config.profile_id,
            "language_pack_id": self.config.language_pack_id,
            "card_template_id": self.config.card_template_id,
            "options": {
                "temperature": self.config.temperature,
                "top_p": self.config.top_p,
                "top_k": self.config.top_k,
                "seed": self.config.seed,
                "num_ctx": self.config.num_ctx,
                "num_predict": self.config.num_predict,
                "thinking": operation_thinking(
                    self.config,
                    operation,
                ),
            },
            "task": task_payload,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _run_cached(
        self,
        *,
        operation: str,
        task_payload: Mapping[str, Any],
        deadline_monotonic: float | None,
        miss: Callable[[], FallbackResultT],
        from_cache: Callable[..., FallbackResultT],
        to_cache: Callable[[FallbackResultT], dict[str, Any]],
        result_factory: Callable[..., FallbackResultT],
    ) -> FallbackResultT:
        started_at = time.perf_counter()
        context = self._log_context()
        key = self.cache_key(operation, task_payload)
        if not self.config.enabled:
            return self._skip_result(
                operation,
                key,
                "disabled",
                started_at,
                result_factory,
            )
        if self.provider is None:
            return self._skip_result(
                operation,
                key,
                "no_provider",
                started_at,
                result_factory,
            )
        if (
            deadline_monotonic is not None
            and time.monotonic() >= deadline_monotonic
        ):
            return self._skip_result(
                operation,
                key,
                "skipped_budget",
                started_at,
                result_factory,
            )

        cached, cached_payload = self.cache.lookup(key)
        if cached and cached_payload is not None:
            self.logger.record(
                "provider.sense_fallback.cache_hit",
                context=context,
                details={
                    "operation": operation,
                    "cache_key": key,
                    "status": "cache_hit",
                    "elapsed_ms": elapsed_ms(started_at),
                },
            )
            return from_cache(cached_payload, cache_key=key)

        try:
            result = miss()
        except Exception as exc:
            failure = external_call_failure_details(exc)
            self.logger.record(
                "provider.sense_fallback.failed",
                context=context,
                details={
                    "operation": operation,
                    "cache_key": key,
                    "status": "error",
                    **failure,
                    "elapsed_ms": elapsed_ms(started_at),
                },
            )
            return result_factory(
                status="error",
                cache_key=key,
                error_type=str(failure["error_type"]),
                error=str(failure["error"]),
                failure_kind=(
                    exc.kind.value
                    if isinstance(exc, ExternalCallError)
                    else ""
                ),
                retryable=(
                    exc.retryable
                    if isinstance(exc, ExternalCallError)
                    else False
                ),
            )

        if result.status == "ok":
            self.cache.put(key, to_cache(result))
        self.logger.record(
            "provider.sense_fallback.completed",
            context=context,
            details={
                "operation": operation,
                "cache_key": key,
                "status": result.status,
                "cache_written": result.status == "ok",
                "elapsed_ms": elapsed_ms(started_at),
            },
        )
        return with_cache_metadata(
            result,
            cache_key=key,
            cached=False,
        )

    def _require_provider(self) -> SenseFallbackModelProvider:
        if self.provider is None:
            raise RuntimeError(
                "sense fallback provider is not configured"
            )
        return self.provider

    def _skip_result(
        self,
        operation: str,
        cache_key: str,
        status: str,
        started_at: float,
        result_factory: Callable[..., FallbackResultT],
    ) -> FallbackResultT:
        self.logger.record(
            "provider.sense_fallback.skipped",
            context=self._log_context(),
            details={
                "operation": operation,
                "cache_key": cache_key,
                "status": status,
                "elapsed_ms": elapsed_ms(started_at),
            },
        )
        return result_factory(status=status, cache_key=cache_key)

    def _log_context(self) -> ProviderEventContext:
        return ProviderEventContext(
            profile_id=self.config.profile_id,
            language_pack_id=self.config.language_pack_id,
            card_template_id=self.config.card_template_id,
            provider_id=self.config.provider_id,
        )


def create_ollama_sense_fallback_service(
    config: SenseFallbackConfig,
    logger: ProviderEventSink,
    *,
    cache_registry: SenseFallbackCacheRegistry,
    client: OllamaChatClient,
) -> CachedSenseFallbackEnrichmentProvider:
    """Create a profile-scoped cached fallback enrichment service."""

    model_provider = (
        OllamaSenseFallbackModelProvider(client, config)
        if config.enabled
        else None
    )
    return CachedSenseFallbackEnrichmentProvider(
        model_provider,
        cache_registry.repository(config.cache_path),
        config,
        logger,
    )
