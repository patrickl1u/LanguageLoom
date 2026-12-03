"""Evidence-backed definition lookup for rare or missing dictionary terms."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from anki_builder_app.content.llm.ollama import OllamaChatClient, invalid_ollama_response
from anki_builder_app.content.llm.sense_fallback.models import (
    DEFAULT_SENSE_FALLBACK_NUM_PREDICT,
    DEFAULT_SENSE_FALLBACK_SEED,
    DEFAULT_SENSE_FALLBACK_TEMPERATURE,
    DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS,
    DEFAULT_SENSE_FALLBACK_TOP_K,
    DEFAULT_SENSE_FALLBACK_TOP_P,
)
from anki_builder_app.external.calls import ExternalCallError, external_call_failure_details
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
    elapsed_ms,
)

DEFAULT_DEFINITION_LOOKUP_PROMPT_VERSION = "v1-zhwiki-evidence-definition-synthesis"
DEFAULT_DEFINITION_LOOKUP_SOURCE = "llm_synthesis:zhwiki"
DEFAULT_CUSTOM_DEFINITION_SOURCE = "custom"
DEFAULT_DEFINITION_LOOKUP_MAX_EXAMPLES = 8
DEFAULT_DEFINITION_LOOKUP_CANDIDATE_LIMIT = 50


@dataclass(frozen=True)
class DefinitionOverride:
    """User-selected definition content for add/edit workflows."""

    definition: str
    source: str = DEFAULT_CUSTOM_DEFINITION_SOURCE
    part_of_speech: str = ""
    definition_flag: str = ""

    @property
    def has_definition(self) -> bool:
        """Return whether this override has usable definition text."""

        return bool(self.definition.strip())


def normalize_definition_override(override: DefinitionOverride) -> DefinitionOverride:
    """Return a definition override with normalized user-entered text."""

    lines = [" ".join(line.split()) for line in str(override.definition or "").splitlines()]
    definition = "\n".join(line for line in lines if line)
    source = " ".join(str(override.source or "").split()) or DEFAULT_CUSTOM_DEFINITION_SOURCE
    part_of_speech = " ".join(str(override.part_of_speech or "").split())
    definition_flag = " ".join(str(override.definition_flag or "").split())
    return DefinitionOverride(
        definition=definition,
        source=source,
        part_of_speech=part_of_speech,
        definition_flag=definition_flag,
    )


def normalize_definition_overrides(
    overrides: Mapping[str, DefinitionOverride],
) -> dict[str, DefinitionOverride]:
    """Return normalized overrides that contain usable definition text."""

    return {
        option_id: normalized
        for option_id, override in overrides.items()
        if (normalized := normalize_definition_override(override)).has_definition
    }


@dataclass(frozen=True)
class DefinitionEvidenceSentence:
    """One exact evidence sentence used for definition synthesis."""

    index: int
    lookup_term: str
    zh: str
    translation: str
    source: str
    source_id: str
    ref: str
    score: float
    example_source: str
    example_flag: str


@dataclass(frozen=True)
class DefinitionLookupResult:
    """Reviewable definition synthesis result plus provenance."""

    status: str
    decision: str = "reject"
    definition_en: str = ""
    part_of_speech: str = ""
    register: str = "unknown"
    confidence: float = 0.0
    evidence: tuple[DefinitionEvidenceSentence, ...] = ()
    evidence_sentence_indices: tuple[int, ...] = ()
    useful_example_indices: tuple[int, ...] = ()
    search_cues: tuple[str, ...] = ()
    reason: str = ""
    definition_source: str = DEFAULT_DEFINITION_LOOKUP_SOURCE
    error_type: str = ""
    error: str = ""
    failure_kind: str = ""
    retryable: bool = False

    @property
    def has_definition(self) -> bool:
        """Return whether this result has a usable user-reviewable definition."""

        return bool(self.definition_en and self.decision in {"accept", "review"})


class DefinitionLookupProvider(Protocol):
    """Provider surface for explicit rare-word definition lookup."""

    def lookup(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms: Sequence[str],
        deadline_monotonic: float | None = None,
    ) -> DefinitionLookupResult:
        """Return an evidence-backed definition lookup result."""


class DefinitionEvidenceProvider(Protocol):
    """Retrieve exact corpus evidence without owning synthesis policy."""

    def collect(
        self,
        terms: Sequence[str],
        *,
        limit: int,
        candidate_limit: int,
    ) -> tuple[DefinitionEvidenceSentence, ...]:
        """Return ordered, deduplicated definition evidence."""


@dataclass(frozen=True)
class ZhwikiDefinitionLookupConfig:
    """Runtime config for zhwiki-backed definition synthesis."""

    enabled: bool
    model: str
    timeout_seconds: int = DEFAULT_SENSE_FALLBACK_TIMEOUT_SECONDS
    max_examples: int = DEFAULT_DEFINITION_LOOKUP_MAX_EXAMPLES
    candidate_limit: int = DEFAULT_DEFINITION_LOOKUP_CANDIDATE_LIMIT
    temperature: float = DEFAULT_SENSE_FALLBACK_TEMPERATURE
    top_p: float = DEFAULT_SENSE_FALLBACK_TOP_P
    top_k: int = DEFAULT_SENSE_FALLBACK_TOP_K
    seed: int = DEFAULT_SENSE_FALLBACK_SEED
    num_predict: int = DEFAULT_SENSE_FALLBACK_NUM_PREDICT
    thinking: bool = False
    prompt_version: str = DEFAULT_DEFINITION_LOOKUP_PROMPT_VERSION


class ZhwikiDefinitionLookupProvider:
    """Synthesize definitions from exact injected zhwiki evidence."""

    def __init__(
        self,
        config: ZhwikiDefinitionLookupConfig,
        evidence_provider: DefinitionEvidenceProvider,
        client: OllamaChatClient,
        logger: ProviderEventSink,
        log_context: ProviderEventContext,
    ) -> None:
        self.config = config
        self.evidence_provider = evidence_provider
        self.client = client
        self.logger = logger
        self.log_context = log_context

    def lookup(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms: Sequence[str],
        deadline_monotonic: float | None = None,
    ) -> DefinitionLookupResult:
        """Return an evidence-backed definition lookup result."""

        started_at = time.perf_counter()
        if not self.config.enabled:
            return self._record_result(
                DefinitionLookupResult(
                    status="disabled",
                    search_cues=tuple(_dedupe_terms((term, primary, secondary, *lookup_terms))),
                    reason="Definition lookup is disabled.",
                ),
                started_at,
            )
        terms = tuple(_dedupe_terms((term, primary, secondary, *lookup_terms)))
        try:
            evidence = self.evidence_provider.collect(
                terms,
                limit=self.config.max_examples,
                candidate_limit=self.config.candidate_limit,
            )
        except Exception as exc:
            return self._record_failure(
                exc,
                evidence=(),
                search_cues=terms,
                reason="Definition evidence lookup failed.",
                started_at=started_at,
            )
        if not evidence:
            return self._record_result(
                DefinitionLookupResult(
                    status="no_evidence",
                    search_cues=terms,
                    reason="No exact zhwiki evidence sentences were found.",
                ),
                started_at,
            )

        payload = self._prompt_payload(
            term=term,
            primary=primary,
            secondary=secondary,
            part_of_speech=part_of_speech,
            lookup_terms=terms,
            evidence=evidence,
        )
        try:
            response = self.client.chat(
                operation="definition_lookup",
                model=self.config.model,
                messages=[
                    {"role": "system", "content": definition_lookup_system_prompt()},
                    {
                        "role": "user",
                        "content": _thinking_prefix(self.config)
                        + definition_lookup_user_prompt(payload),
                    },
                ],
                options={
                    "temperature": self.config.temperature,
                    "top_p": self.config.top_p,
                    "top_k": self.config.top_k,
                    "seed": self.config.seed,
                    "num_predict": self.config.num_predict,
                },
                timeout_seconds=self.config.timeout_seconds,
                deadline_monotonic=deadline_monotonic,
            )
            try:
                result = _parse_definition_lookup_response(
                    response,
                    evidence,
                    fallback_search_cues=terms,
                )
            except (TypeError, ValueError) as exc:
                raise invalid_ollama_response(
                    "definition_lookup",
                    "returned an invalid definition payload",
                ) from exc
        except Exception as exc:
            return self._record_failure(
                exc,
                evidence=evidence,
                search_cues=terms,
                reason="Definition synthesis failed.",
                started_at=started_at,
            )
        return self._record_result(result, started_at)

    def _record_failure(
        self,
        exc: Exception,
        *,
        evidence: tuple[DefinitionEvidenceSentence, ...],
        search_cues: tuple[str, ...],
        reason: str,
        started_at: float,
    ) -> DefinitionLookupResult:
        failure = external_call_failure_details(exc)
        result = DefinitionLookupResult(
            status="error",
            evidence=evidence,
            search_cues=search_cues,
            reason=reason,
            error_type=str(failure["error_type"]),
            error=str(failure["error"]),
            failure_kind=(exc.kind.value if isinstance(exc, ExternalCallError) else ""),
            retryable=(exc.retryable if isinstance(exc, ExternalCallError) else False),
        )
        self.logger.record(
            "provider.definition_lookup.failed",
            context=self.log_context,
            details={
                "operation": "definition_lookup",
                "status": result.status,
                "evidence_count": len(evidence),
                **failure,
                "elapsed_ms": elapsed_ms(started_at),
            },
        )
        return result

    def _record_result(
        self,
        result: DefinitionLookupResult,
        started_at: float,
    ) -> DefinitionLookupResult:
        event_type = (
            "provider.definition_lookup.completed"
            if result.status == "ok"
            else "provider.definition_lookup.skipped"
        )
        self.logger.record(
            event_type,
            context=self.log_context,
            details={
                "operation": "definition_lookup",
                "status": result.status,
                "decision": result.decision,
                "evidence_count": len(result.evidence),
                "elapsed_ms": elapsed_ms(started_at),
            },
        )
        return result

    def _prompt_payload(
        self,
        *,
        term: str,
        primary: str,
        secondary: str,
        part_of_speech: str,
        lookup_terms: Sequence[str],
        evidence: tuple[DefinitionEvidenceSentence, ...],
    ) -> dict[str, Any]:
        return {
            "prompt_version": self.config.prompt_version,
            "target": {
                "term": term,
                "primary": primary,
                "secondary": secondary,
                "lookup_terms": list(lookup_terms),
                "expected_part_of_speech": part_of_speech,
            },
            "evidence_policy": {
                "allowed_sources": ["local zhwiki exact-sentence evidence"],
                "forbidden": [
                    "Do not infer the definition from individual characters alone.",
                    "Do not claim a source that is not in evidence.",
                    "Do not use unsupported memory to add details.",
                ],
            },
            "zhwiki_sentences": [asdict(item) for item in evidence],
        }


def definition_lookup_system_prompt() -> str:
    """Return the system prompt for evidence-backed definition lookup."""

    return (
        "You synthesize cautious English definitions for Mandarin vocabulary cards. "
        "Use only the supplied evidence. Treat new slang, proper names, and "
        "metalinguistic mentions conservatively. Return JSON only."
    )


def definition_lookup_user_prompt(payload: Mapping[str, Any]) -> str:
    """Return the user prompt for evidence-backed definition lookup."""

    return f"""
Target and evidence:
{json.dumps(payload, ensure_ascii=False, indent=2)}

Task:
Synthesize a concise English definition for the target term only if the local zhwiki
sentences support it. Prefer a review decision for recent slang or when the evidence
is mostly metalinguistic. Reject if the sentences only contain component words or do
not support a stable meaning.

Rules:
- Define the compound term, not its individual characters.
- Obey the expected part of speech when supplied; otherwise infer the most likely part of speech from evidence.
- Identify register when supported: modern, formal, technical, slang, idiom, literary, or unknown.
- Mark useful_example_indices only for sentences that naturally demonstrate usage.
- Metalinguistic sentences like "the term X means..." may support the definition but are weaker examples.
- Keep definition_en short enough for an Anki definition field.
- If the evidence is insufficient, set decision to reject and leave definition_en empty.

Return JSON:
{{
  "decision": "accept|review|reject",
  "definition_en": "concise English definition",
  "part_of_speech": "Noun",
  "register": "slang",
  "confidence": 0.0,
  "evidence_sentence_indices": [1],
  "useful_example_indices": [2],
  "search_cues": ["target term", "variant"],
  "reason": "short evidence-based reason"
}}
""".strip()


def _parse_definition_lookup_response(
    response: str,
    evidence: tuple[DefinitionEvidenceSentence, ...],
    *,
    fallback_search_cues: tuple[str, ...],
) -> DefinitionLookupResult:
    payload = json.loads(_extract_json_object(response))
    evidence_indices = {item.index for item in evidence}
    search_cues = tuple(
        _dedupe_terms(
            [str(value) for value in payload.get("search_cues", []) if str(value).strip()]
        )
    )
    return DefinitionLookupResult(
        status="ok",
        decision=_normalize_choice(payload.get("decision"), {"accept", "review", "reject"}, default="review"),
        definition_en=str(payload.get("definition_en", "")).strip()[:500],
        part_of_speech=str(payload.get("part_of_speech", "")).strip()[:80],
        register=_normalize_choice(
            payload.get("register"),
            {"modern", "formal", "technical", "slang", "idiom", "literary", "unknown"},
            default="unknown",
        ),
        confidence=_clamp_float(payload.get("confidence", 0.0)),
        evidence=evidence,
        evidence_sentence_indices=tuple(index for index in _int_list(payload.get("evidence_sentence_indices")) if index in evidence_indices),
        useful_example_indices=tuple(index for index in _int_list(payload.get("useful_example_indices")) if index in evidence_indices),
        search_cues=search_cues or fallback_search_cues,
        reason=str(payload.get("reason", "")).strip()[:700],
    )


def _thinking_prefix(config: ZhwikiDefinitionLookupConfig) -> str:
    if config.thinking:
        return ""
    return "/no_think\n" if "qwen3" in config.model.casefold() else ""


def _extract_json_object(text: str) -> str:
    cleaned = _remove_think_blocks(text).strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end < start:
        raise ValueError("model response did not contain a JSON object")
    return cleaned[start:end + 1]


def _remove_think_blocks(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)


def _normalize_choice(value: object, allowed: set[str], *, default: str) -> str:
    normalized = str(value or "").strip().casefold()
    return normalized if normalized in allowed else default


def _clamp_float(value: object) -> float:
    if not isinstance(value, (str, int, float)):
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def _int_list(value: object) -> tuple[int, ...]:
    if not isinstance(value, list):
        return ()
    results: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number not in results:
            results.append(number)
    return tuple(results)


def _dedupe_terms(values: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    terms: list[str] = []
    for value in values:
        term = str(value or "").strip()
        if not term or term in seen:
            continue
        seen.add(term)
        terms.append(term)
    return terms
