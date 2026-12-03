"""Thread-safe persistence and codecs for sense-fallback results."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from anki_builder_app.persistence.json_cache import LockedJsonCache

from .models import (
    FallbackResultT,
    LLM_GENERATED_EXAMPLE_FLAG,
    LLM_GENERATED_EXAMPLE_SOURCE,
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)
from .parsing import clamp_float


class JsonSenseFallbackCacheRepository(
    LockedJsonCache[dict[str, Any]]
):
    """JSON cache for definition, generation, and judge results."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, normalize=normalize_sense_fallback_cache)


class SenseFallbackCacheRegistry:
    """Own one cache repository and lock for each configured cache path."""

    def __init__(self) -> None:
        self._repositories: dict[
            Path,
            JsonSenseFallbackCacheRepository,
        ] = {}
        self._lock = threading.RLock()

    def repository(
        self,
        path: str | Path,
    ) -> JsonSenseFallbackCacheRepository:
        """Return the shared repository for one canonical file path."""

        canonical_path = Path(path).resolve()
        with self._lock:
            repository = self._repositories.get(canonical_path)
            if repository is None:
                repository = JsonSenseFallbackCacheRepository(canonical_path)
                self._repositories[canonical_path] = repository
            return repository


def normalize_sense_fallback_cache(
    value: object,
) -> dict[str, dict[str, Any]]:
    """Drop malformed cache entries while retaining JSON mappings."""

    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): dict(item)
        for key, item in value.items()
        if isinstance(item, Mapping)
    }


def definition_to_cache(
    result: DefinitionFallbackResult,
) -> dict[str, Any]:
    """Serialize a definition result without transient metadata."""

    return {
        "definition": result.definition,
        "confidence": result.confidence,
        "notes": result.notes,
        "source": result.source,
    }


def definition_from_cache(
    payload: Mapping[str, Any],
    *,
    cache_key: str,
) -> DefinitionFallbackResult:
    """Deserialize one cached definition result."""

    return DefinitionFallbackResult(
        status="ok",
        definition=str(payload.get("definition", "")).strip(),
        confidence=clamp_float(payload.get("confidence", 0.0)),
        notes=str(payload.get("notes", "")).strip(),
        source=(
            str(
                payload.get(
                    "source",
                    LLM_GENERATED_EXAMPLE_SOURCE,
                )
            ).strip()
            or LLM_GENERATED_EXAMPLE_SOURCE
        ),
        cache_key=cache_key,
        cached=True,
    )


def generation_to_cache(
    result: ExampleGenerationResult,
) -> dict[str, Any]:
    """Serialize generated candidates without transient metadata."""

    return {
        "candidates": [
            asdict(candidate) for candidate in result.candidates
        ],
        "notes": result.notes,
        "source": result.source,
        "flag": result.flag,
    }


def generation_from_cache(
    payload: Mapping[str, Any],
    *,
    cache_key: str,
) -> ExampleGenerationResult:
    """Deserialize one cached generation result."""

    raw_candidates = payload.get("candidates", [])
    candidates = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if not isinstance(item, Mapping):
                continue
            candidates.append(
                LlmGeneratedExampleCandidate(
                    zh=str(item.get("zh", "")).strip(),
                    rationale=str(item.get("rationale", "")).strip(),
                    register=(
                        str(item.get("register", "modern")).strip()
                        or "modern"
                    ),
                )
            )
    return ExampleGenerationResult(
        status="ok",
        candidates=tuple(candidates),
        notes=str(payload.get("notes", "")).strip(),
        source=(
            str(
                payload.get(
                    "source",
                    LLM_GENERATED_EXAMPLE_SOURCE,
                )
            ).strip()
            or LLM_GENERATED_EXAMPLE_SOURCE
        ),
        flag=(
            str(
                payload.get(
                    "flag",
                    LLM_GENERATED_EXAMPLE_FLAG,
                )
            ).strip()
            or LLM_GENERATED_EXAMPLE_FLAG
        ),
        cache_key=cache_key,
        cached=True,
    )


def judgement_to_cache(
    result: ExampleJudgementResult,
) -> dict[str, Any]:
    """Serialize strict judgement output without transient metadata."""

    return {
        "row_decision": result.row_decision,
        "row_reason": result.row_reason,
        "suggested_search_cues": list(result.suggested_search_cues),
        "candidates": [
            asdict(candidate) for candidate in result.candidates
        ],
        "source": result.source,
        "flag": result.flag,
    }


def judgement_from_cache(
    payload: Mapping[str, Any],
    *,
    cache_key: str,
) -> ExampleJudgementResult:
    """Deserialize one cached judgement result."""

    raw_candidates = payload.get("candidates", [])
    candidates = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if not isinstance(item, Mapping):
                continue
            candidates.append(
                LlmJudgedExampleCandidate(
                    zh=str(item.get("zh", "")).strip(),
                    decision=(
                        str(item.get("decision", "reject")).strip()
                        or "reject"
                    ),
                    sense_match_score=clamp_float(
                        item.get("sense_match_score", 0.0)
                    ),
                    pos_match_score=clamp_float(
                        item.get("pos_match_score", 0.0)
                    ),
                    naturalness_score=clamp_float(
                        item.get("naturalness_score", 0.0)
                    ),
                    study_value_score=clamp_float(
                        item.get("study_value_score", 0.0)
                    ),
                    ambiguity_score=clamp_float(
                        item.get("ambiguity_score", 0.0)
                    ),
                    reason=str(item.get("reason", "")).strip(),
                )
            )
    cues = payload.get("suggested_search_cues", [])
    return ExampleJudgementResult(
        status="ok",
        row_decision=(
            str(payload.get("row_decision", "manual_review")).strip()
            or "manual_review"
        ),
        row_reason=str(payload.get("row_reason", "")).strip(),
        suggested_search_cues=(
            tuple(str(item).strip() for item in cues if str(item).strip())
            if isinstance(cues, list)
            else ()
        ),
        candidates=tuple(candidates),
        source=(
            str(
                payload.get(
                    "source",
                    LLM_GENERATED_EXAMPLE_SOURCE,
                )
            ).strip()
            or LLM_GENERATED_EXAMPLE_SOURCE
        ),
        flag=(
            str(
                payload.get(
                    "flag",
                    LLM_GENERATED_EXAMPLE_FLAG,
                )
            ).strip()
            or LLM_GENERATED_EXAMPLE_FLAG
        ),
        cache_key=cache_key,
        cached=True,
    )


def with_cache_metadata(
    result: FallbackResultT,
    *,
    cache_key: str,
    cached: bool,
) -> FallbackResultT:
    """Attach cache identity without mutating an immutable result."""

    return replace(result, cache_key=cache_key, cached=cached)
