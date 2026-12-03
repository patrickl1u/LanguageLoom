"""Immutable sense-fallback configuration, tasks, and results."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar


DEFAULT_SENSE_FALLBACK_MODEL = "qwen3:14b"
DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS = 90
DEFAULT_SENSE_FALLBACK_TEMPERATURE = 0.0
DEFAULT_SENSE_FALLBACK_TOP_P = 0.2
DEFAULT_SENSE_FALLBACK_TOP_K = 1
DEFAULT_SENSE_FALLBACK_SEED = 7
DEFAULT_SENSE_FALLBACK_NUM_CTX = 8192
DEFAULT_SENSE_FALLBACK_NUM_PREDICT = 1024
DEFAULT_SENSE_FALLBACK_CANDIDATE_COUNT = 4
DEFAULT_SENSE_FALLBACK_PROMPT_VERSION = "v1-ollama-sense-fallback"
LLM_GENERATED_SOURCE = "llm"
LLM_GENERATED_EXAMPLE_SOURCE = LLM_GENERATED_SOURCE
LLM_GENERATED_EXAMPLE_FLAG = "LLM-generated"

ROW_DECISIONS = {
    "llm_review_candidate",
    "prefer_idiom_card",
    "needs_native_review",
    "merge_or_drop",
    "manual_review",
    "no_good_llm_candidate",
}
CANDIDATE_DECISIONS = {"review_candidate", "reject"}
REGISTERS = {"modern", "formal", "technical", "slang", "idiom", "literary"}


@dataclass(frozen=True)
class SenseFallbackConfig:
    """Profile-scoped config and cache identity for fallback enrichment."""

    enabled: bool
    model: str
    timeout_seconds: int
    cache_path: Path
    cache_version: str
    profile_id: str
    language_pack_id: str
    card_template_id: str
    provider_id: str = "ollama"
    prompt_version: str = DEFAULT_SENSE_FALLBACK_PROMPT_VERSION
    temperature: float = DEFAULT_SENSE_FALLBACK_TEMPERATURE
    top_p: float = DEFAULT_SENSE_FALLBACK_TOP_P
    top_k: int = DEFAULT_SENSE_FALLBACK_TOP_K
    seed: int = DEFAULT_SENSE_FALLBACK_SEED
    num_ctx: int = DEFAULT_SENSE_FALLBACK_NUM_CTX
    num_predict: int = DEFAULT_SENSE_FALLBACK_NUM_PREDICT
    thinking: bool = False
    definition_model: str = ""
    example_generation_model: str = ""
    example_judge_model: str = ""
    definition_thinking: bool | None = None
    example_generation_thinking: bool | None = None
    example_judge_thinking: bool | None = None


@dataclass(frozen=True)
class LlmFallbackSense:
    """One sibling or target definition sense exposed to the fallback model."""

    sense_index: int
    definition: str


@dataclass(frozen=True)
class LlmDefinitionTask:
    """One missing or weak definition fallback request."""

    term: str
    primary: str
    secondary: str
    part_of_speech: str
    pronunciation: str = ""
    current_definition: str = ""
    current_definition_source: str = ""
    sibling_senses: tuple[LlmFallbackSense, ...] = ()
    notes: str = ""


@dataclass(frozen=True)
class LlmExampleTask:
    """One unresolved or suspended sense needing fallback example review."""

    term: str
    primary: str
    secondary: str
    part_of_speech: str
    sense_index: int
    definition: str
    pronunciation: str = ""
    sibling_senses: tuple[LlmFallbackSense, ...] = ()
    current_example: str = ""
    current_example_source: str = ""
    rejected_example: str = ""
    rejected_example_source: str = ""
    notes: str = ""


@dataclass(frozen=True)
class DefinitionFallbackResult:
    """Generated definition fallback output plus status metadata."""

    status: str
    definition: str = ""
    confidence: float = 0.0
    notes: str = ""
    source: str = LLM_GENERATED_EXAMPLE_SOURCE
    cache_key: str = ""
    cached: bool = False
    error_type: str = ""
    error: str = ""
    failure_kind: str = ""
    retryable: bool = False


@dataclass(frozen=True)
class LlmGeneratedExampleCandidate:
    """One generated Mandarin example candidate."""

    zh: str
    rationale: str = ""
    register: str = "modern"


@dataclass(frozen=True)
class ExampleGenerationResult:
    """Generated candidate examples plus status metadata."""

    status: str
    candidates: tuple[LlmGeneratedExampleCandidate, ...] = ()
    notes: str = ""
    source: str = LLM_GENERATED_EXAMPLE_SOURCE
    flag: str = LLM_GENERATED_EXAMPLE_FLAG
    cache_key: str = ""
    cached: bool = False
    error_type: str = ""
    error: str = ""
    failure_kind: str = ""
    retryable: bool = False


@dataclass(frozen=True)
class LlmJudgedExampleCandidate:
    """Strict judge decision for one generated example candidate."""

    zh: str
    decision: str
    sense_match_score: float
    pos_match_score: float
    naturalness_score: float
    study_value_score: float
    ambiguity_score: float
    reason: str = ""


@dataclass(frozen=True)
class ExampleJudgementResult:
    """Strict judge output for generated fallback examples."""

    status: str
    row_decision: str = "manual_review"
    row_reason: str = ""
    suggested_search_cues: tuple[str, ...] = ()
    candidates: tuple[LlmJudgedExampleCandidate, ...] = ()
    source: str = LLM_GENERATED_EXAMPLE_SOURCE
    flag: str = LLM_GENERATED_EXAMPLE_FLAG
    cache_key: str = ""
    cached: bool = False
    error_type: str = ""
    error: str = ""
    failure_kind: str = ""
    retryable: bool = False

    @property
    def review_candidates(self) -> tuple[LlmJudgedExampleCandidate, ...]:
        """Return generated examples that are useful only for human review."""

        if self.row_decision != "llm_review_candidate":
            return ()
        return tuple(
            candidate
            for candidate in self.candidates
            if candidate.decision == "review_candidate"
        )


FallbackResultT = TypeVar(
    "FallbackResultT",
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
)
