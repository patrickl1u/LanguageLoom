"""Ports implemented by sense-fallback enrichment and model adapters."""

from __future__ import annotations

from typing import Protocol

from .models import (
    DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmDefinitionTask,
    LlmExampleTask,
)


class SenseFallbackEnrichmentProvider(Protocol):
    """Cached application-facing fallback enrichment boundary."""

    def generate_definition(
        self,
        task: LlmDefinitionTask,
        *,
        deadline_monotonic: float | None = None,
    ) -> DefinitionFallbackResult:
        """Return a generated definition fallback or structured non-success."""

    def generate_examples(
        self,
        task: LlmExampleTask,
        *,
        candidate_count: int = DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT,
        deadline_monotonic: float | None = None,
    ) -> ExampleGenerationResult:
        """Return generated Mandarin examples for strict judging."""

    def judge_examples(
        self,
        task: LlmExampleTask,
        generation: ExampleGenerationResult,
        *,
        deadline_monotonic: float | None = None,
    ) -> ExampleJudgementResult:
        """Return strict audit decisions for generated examples."""


class SenseFallbackModelProvider(Protocol):
    """Uncached model adapter for fallback enrichment."""

    def generate_definition(
        self,
        task: LlmDefinitionTask,
        *,
        deadline_monotonic: float | None,
    ) -> DefinitionFallbackResult:
        """Generate one fallback definition."""

    def generate_examples(
        self,
        task: LlmExampleTask,
        *,
        candidate_count: int,
        deadline_monotonic: float | None,
    ) -> ExampleGenerationResult:
        """Generate fallback example candidates."""

    def judge_examples(
        self,
        task: LlmExampleTask,
        generation: ExampleGenerationResult,
        *,
        deadline_monotonic: float | None,
    ) -> ExampleJudgementResult:
        """Judge generated fallback examples."""
