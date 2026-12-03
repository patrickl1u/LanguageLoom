"""Strict schemas, prompts, and parsers for semantic critic batches."""

from __future__ import annotations

import json
from collections.abc import Mapping

from .models import (
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
    AutoSplitSemanticCriticDecision,
)


_FIELDS = frozenset(
    {
        "confirmed",
        "selected_sense_id",
        "example_quality_confirmed",
        "identity_alignment_confirmed",
    }
)
_CRITIC_WIRE_BOOLEAN_FIELDS = (
    ("v", "confirmed"),
    ("q", "example_quality_confirmed"),
    ("i", "identity_alignment_confirmed"),
)
_CRITIC_WIRE_FIELDS = (
    "c",
    "s",
    *(wire_field for wire_field, _ in _CRITIC_WIRE_BOOLEAN_FIELDS),
)
SEMANTIC_CRITIC_BATCH_WIRE_LEGEND = (
    "Compact output keys: d=ordered decisions; for each decision "
    "c=case_index, s=selected_sense_index, v=confirmed, "
    "q=example_quality_confirmed, i=identity_alignment_confirmed."
)
MAX_SEMANTIC_CRITIC_PROMPT_CHARACTERS = 8_192

_CRITIC_PROPERTIES: dict[str, object] = {
    "confirmed": {"type": "boolean"},
    "selected_sense_id": {"type": "string"},
    "example_quality_confirmed": {"type": "boolean"},
    "identity_alignment_confirmed": {"type": "boolean"},
}
SEMANTIC_CRITIC_JSON_SCHEMA: Mapping[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "confirmed",
        "selected_sense_id",
        "example_quality_confirmed",
        "identity_alignment_confirmed",
    ],
    "properties": _CRITIC_PROPERTIES,
}


def semantic_critic_batch_response_json_schema(
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> Mapping[str, object]:
    """Return the strict response schema for one exact ordered case family."""

    _validate_critic_family(review_cases)
    item_properties: dict[str, object] = {
        "c": {
            "type": "integer",
            "enum": list(range(len(review_cases))),
        },
        "s": {
            "type": "integer",
            "enum": list(range(len(review_cases[0].senses))),
        },
        **{
            wire_field: {"type": "boolean"}
            for wire_field, _ in _CRITIC_WIRE_BOOLEAN_FIELDS
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["d"],
        "properties": {
            "d": {
                "type": "array",
                "minItems": len(review_cases),
                "maxItems": len(review_cases),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": list(_CRITIC_WIRE_FIELDS),
                    "properties": item_properties,
                },
            }
        },
    }


def build_semantic_critic_batch_prompt(
    review_cases: tuple[AutoSplitReviewCase, ...],
    reviewers: tuple[AutoSplitReviewerDecision, ...],
) -> str:
    _validate_critic_family(review_cases)
    if len(reviewers) != len(review_cases):
        raise ValueError("semantic critic reviewer count does not match its cases")
    first = review_cases[0]
    payload = {
        "term": first.term,
        "senses": [
            {
                "sense_index": index,
                "part_of_speech": sense.part_of_speech,
                "definition": sense.definition,
                "pronunciation": sense.pronunciation,
            }
            for index, sense in enumerate(first.senses)
        ],
        "cases": [
            {
                "case_index": index,
                "case_id": review_case.case_id,
                "selected_sense_index": _selected_sense_index(review_case),
                "candidate_sentence": review_case.candidate.sentence,
                "reviewer_decision": {
                    "accepted": reviewer.accepted,
                    "selected_sense_index": _sense_index(
                        review_case,
                        reviewer.selected_sense_id,
                    ),
                },
            }
            for index, (review_case, reviewer) in enumerate(
                zip(review_cases, reviewers, strict=True)
            )
        ],
    }
    prompt = (
        "Independently confirm every reviewer decision and example quality. "
        "Return one decision for every case in the supplied order and only "
        "the supplied JSON schema.\n"
        + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    if len(prompt) > MAX_SEMANTIC_CRITIC_PROMPT_CHARACTERS:
        raise ValueError("semantic critic prompt exceeds the deterministic bound")
    return prompt


def parse_semantic_critic_batch_response(
    value: str | Mapping[str, object],
    *,
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> tuple[AutoSplitSemanticCriticDecision, ...]:
    """Parse one complete response with exact ordered case identities."""

    _validate_critic_family(review_cases)
    payload = _mapping(value)
    if set(payload) != {"d"}:
        raise ValueError("semantic critic batch fields do not match the strict schema")
    raw_decisions = payload["d"]
    if not isinstance(raw_decisions, list) or not all(
        isinstance(item, dict) for item in raw_decisions
    ):
        raise ValueError("semantic critic batch decisions must be JSON objects")
    decisions: list[AutoSplitSemanticCriticDecision] = []
    for case_index, (review_case, item) in enumerate(
        zip(review_cases, raw_decisions, strict=True)
    ):
        if set(item) != set(_CRITIC_WIRE_FIELDS):
            raise ValueError(
                "semantic critic batch item fields do not match the strict schema"
            )
        observed_case_index = item["c"]
        observed_sense_index = item["s"]
        if (
            type(observed_case_index) is not int
            or type(observed_sense_index) is not int
            or observed_case_index != case_index
            or observed_sense_index != _selected_sense_index(review_case)
        ):
            raise ValueError(
                "semantic critic batch case or sense identities changed order"
            )
        domain_response: dict[str, object] = {
            "selected_sense_id": review_case.selected_sense_id,
        }
        domain_response.update(
            {
                domain_field: item[wire_field]
                for wire_field, domain_field in _CRITIC_WIRE_BOOLEAN_FIELDS
            }
        )
        decisions.append(
            parse_semantic_critic_response(
                domain_response,
                expected_sense_ids=frozenset({review_case.selected_sense_id}),
            )
        )
    return tuple(decisions)


def parse_semantic_critic_response(
    value: str | Mapping[str, object],
    *,
    expected_sense_ids: frozenset[str],
) -> AutoSplitSemanticCriticDecision:
    payload = _mapping(value)
    if set(payload) != _FIELDS:
        raise ValueError("semantic critic fields do not match the strict schema")
    selected = payload["selected_sense_id"]
    if not isinstance(selected, str) or selected not in expected_sense_ids:
        raise ValueError("semantic critic selected an unknown sense")
    boolean_fields = _FIELDS - {"selected_sense_id"}
    if any(type(payload[field]) is not bool for field in boolean_fields):
        raise ValueError("semantic critic decision fields must be booleans")
    return AutoSplitSemanticCriticDecision(
        confirmed=_boolean(payload, "confirmed"),
        selected_sense_id=selected,
        example_quality_confirmed=_boolean(
            payload, "example_quality_confirmed"
        ),
        identity_alignment_confirmed=_boolean(
            payload, "identity_alignment_confirmed"
        ),
    )


def evaluate_semantic_critic_decision(
    decision: AutoSplitSemanticCriticDecision,
    *,
    expected_sense_id: str,
    confirmation_gate: AutoSplitGateCode,
) -> tuple[tuple[AutoSplitGateCode, ...], AutoSplitReasonCode | None]:
    """Map a strict critic decision to its first or consensus gate."""

    if confirmation_gate not in {
        AutoSplitGateCode.SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED,
        AutoSplitGateCode.SEMANTIC_CRITIC_CONSENSUS_PASSED,
    }:
        raise ValueError("semantic critic gate must name a critic stage")
    if decision.selected_sense_id != expected_sense_id:
        return (), AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
    if not decision.example_quality_confirmed:
        return (), AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO
    if not decision.confirmed or not decision.identity_alignment_confirmed:
        return (), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
    return (confirmation_gate,), None


def _mapping(value: str | Mapping[str, object]) -> Mapping[str, object]:
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("semantic critic response is not valid JSON") from exc
        if not isinstance(decoded, dict):
            raise ValueError("semantic critic response must be a JSON object")
        return decoded
    return value


def _boolean(payload: Mapping[str, object], field: str) -> bool:
    value = payload[field]
    if type(value) is not bool:
        raise ValueError("semantic critic decision fields must be booleans")
    return value


def _validate_critic_family(
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> None:
    if not review_cases:
        raise ValueError("semantic critic batch must contain at least one case")
    case_ids = tuple(review_case.case_id for review_case in review_cases)
    if any(not case_id for case_id in case_ids) or len(set(case_ids)) != len(case_ids):
        raise ValueError(
            "semantic critic case identities must be non-empty and unique"
        )
    first = review_cases[0]
    if any(
        review_case.term != first.term or review_case.senses != first.senses
        for review_case in review_cases[1:]
    ):
        raise ValueError("semantic critic cases must share one term and sense family")
    sense_ids = tuple(sense.sense_id for sense in first.senses)
    if any(not sense_id for sense_id in sense_ids) or len(set(sense_ids)) != len(
        sense_ids
    ):
        raise ValueError(
            "semantic critic sense identities must be non-empty and unique"
        )
    for review_case in review_cases:
        if review_case.selected_sense_id not in sense_ids:
            raise ValueError("semantic critic selected an unknown sense")


def _selected_sense_index(review_case: AutoSplitReviewCase) -> int:
    return _sense_index(review_case, review_case.selected_sense_id)


def _sense_index(review_case: AutoSplitReviewCase, sense_id: str) -> int:
    try:
        return tuple(sense.sense_id for sense in review_case.senses).index(sense_id)
    except ValueError as exc:
        raise ValueError("semantic critic reviewer selected an unknown sense") from exc
