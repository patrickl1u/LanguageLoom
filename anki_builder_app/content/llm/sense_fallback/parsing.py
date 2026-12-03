"""Validation and normalization of sense-fallback model responses."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

from .models import (
    CANDIDATE_DECISIONS,
    REGISTERS,
    ROW_DECISIONS,
    DefinitionFallbackResult,
    ExampleGenerationResult,
    ExampleJudgementResult,
    LlmGeneratedExampleCandidate,
    LlmJudgedExampleCandidate,
)


def parse_definition_response(response: str) -> DefinitionFallbackResult:
    """Parse one definition response from a model JSON envelope."""

    payload = json.loads(extract_json_object(response))
    return DefinitionFallbackResult(
        status="ok",
        definition=str(payload.get("definition", "")).strip()[:500],
        confidence=clamp_float(payload.get("confidence", 0.0)),
        notes=str(payload.get("notes", "")).strip()[:700],
    )


def parse_generation_response(response: str) -> ExampleGenerationResult:
    """Parse generated example candidates from a model JSON envelope."""

    payload = json.loads(extract_json_object(response))
    raw_candidates = payload.get("candidates", [])
    candidates: list[LlmGeneratedExampleCandidate] = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if not isinstance(item, Mapping):
                continue
            zh = str(item.get("zh", "")).strip()
            if not zh:
                continue
            register = str(item.get("register", "modern")).strip().lower()
            if register not in REGISTERS:
                register = "modern"
            candidates.append(
                LlmGeneratedExampleCandidate(
                    zh=zh[:200],
                    rationale=str(item.get("rationale", "")).strip()[:700],
                    register=register,
                )
            )
    return ExampleGenerationResult(
        status="ok",
        candidates=tuple(candidates),
        notes=str(payload.get("notes", "")).strip()[:700],
    )


def parse_judgement_response(response: str) -> ExampleJudgementResult:
    """Parse strict judge decisions from a model JSON envelope."""

    payload = json.loads(extract_json_object(response))
    row_decision = (
        str(payload.get("row_decision", "manual_review")).strip().lower()
    )
    if row_decision not in ROW_DECISIONS:
        row_decision = "manual_review"
    raw_candidates = payload.get("candidates", [])
    candidates: list[LlmJudgedExampleCandidate] = []
    if isinstance(raw_candidates, list):
        for item in raw_candidates:
            if not isinstance(item, Mapping):
                continue
            decision = str(item.get("decision", "reject")).strip().lower()
            if decision not in CANDIDATE_DECISIONS:
                decision = "reject"
            candidates.append(
                LlmJudgedExampleCandidate(
                    zh=str(item.get("zh", "")).strip()[:200],
                    decision=decision,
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
                    reason=str(item.get("reason", "")).strip()[:700],
                )
            )
    cues = payload.get("suggested_search_cues", [])
    suggested_search_cues = (
        tuple(str(item).strip()[:100] for item in cues if str(item).strip())
        if isinstance(cues, list)
        else ()
    )
    return ExampleJudgementResult(
        status="ok",
        row_decision=row_decision,
        row_reason=str(payload.get("row_reason", "")).strip()[:700],
        suggested_search_cues=suggested_search_cues,
        candidates=tuple(candidates),
    )


def extract_json_object(text: str) -> str:
    """Extract a JSON object while ignoring optional model thinking text."""

    stripped = re.sub(
        r"<think>.*?</think>",
        "",
        text.strip(),
        flags=re.I | re.S,
    ).strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    match = re.search(r"\{.*\}", stripped, re.S)
    if not match:
        raise ValueError(f"LLM response did not contain JSON: {text[:200]}")
    return match.group(0)


def clamp_float(value: object) -> float:
    """Coerce a model score into the inclusive zero-to-one range."""

    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))
