"""Strict schemas, prompts, and parsers for semantic reviewer batches."""

from __future__ import annotations

import json
from collections.abc import Mapping

from .models import (
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
)


_FIELDS = (
    "accepted",
    "selected_sense_id",
    "independent_lexeme",
    "part_of_speech_match",
    "complete_clause",
    "context_independent",
    "natural_enough",
    "generalizable",
    "learner_useful",
)
_BOOLEAN_FIELDS = tuple(field for field in _FIELDS if field != "selected_sense_id")
_REVIEW_WIRE_BOOLEAN_FIELDS = (
    ("a", "accepted"),
    ("i", "independent_lexeme"),
    ("p", "part_of_speech_match"),
    ("q", "complete_clause"),
    ("x", "context_independent"),
    ("n", "natural_enough"),
    ("g", "generalizable"),
    ("l", "learner_useful"),
)
_REVIEW_WIRE_FIELDS = (
    "c",
    "s",
    *(wire_field for wire_field, _ in _REVIEW_WIRE_BOOLEAN_FIELDS),
)
REVIEW_BATCH_WIRE_LEGEND = (
    "Compact output keys: d=ordered decisions; for each decision "
    "c=case_index, s=selected_sense_index, a=accepted, "
    "i=independent_lexeme, p=part_of_speech_match, q=complete_clause, "
    "x=context_independent, n=natural_enough, "
    "g=generalizable, l=learner_useful."
)
MAX_REVIEW_PROMPT_CHARACTERS = 8_192

_REVIEW_PROPERTIES: dict[str, object] = {
    "accepted": {"type": "boolean"},
    "selected_sense_id": {"type": "string"},
    "independent_lexeme": {"type": "boolean"},
    "part_of_speech_match": {"type": "boolean"},
    "complete_clause": {"type": "boolean"},
    "context_independent": {"type": "boolean"},
    "natural_enough": {"type": "boolean"},
    "generalizable": {"type": "boolean"},
    "learner_useful": {"type": "boolean"},
}
REVIEW_RESPONSE_JSON_SCHEMA: Mapping[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(_FIELDS),
    "properties": _REVIEW_PROPERTIES,
}


def review_batch_response_json_schema(
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> Mapping[str, object]:
    """Return the strict response schema for one exact ordered case family."""

    _validate_review_family(review_cases)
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
            for wire_field, _ in _REVIEW_WIRE_BOOLEAN_FIELDS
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
                    "required": list(_REVIEW_WIRE_FIELDS),
                    "properties": item_properties,
                },
            }
        },
    }


def build_review_batch_prompt(
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> str:
    """Build one shared, data-only prompt for an ordered review family."""

    _validate_review_family(review_cases)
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
                "candidate": {
                    "sentence": review_case.candidate.sentence,
                    "matched_target": review_case.candidate.matched_target,
                },
            }
            for index, review_case in enumerate(review_cases)
        ],
    }
    prompt = (
        "Independently evaluate whether each paired example uniquely supports "
        "its selected sense. Return one decision for every case in the supplied "
        "order and only the supplied JSON schema.\n"
        + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    if len(prompt) > MAX_REVIEW_PROMPT_CHARACTERS:
        raise ValueError("review batch prompt exceeds the deterministic bound")
    return prompt


def parse_review_batch_response(
    value: str | Mapping[str, object],
    *,
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> tuple[AutoSplitReviewerDecision, ...]:
    """Parse one complete response with exact ordered case identities."""

    _validate_review_family(review_cases)
    payload = _mapping(value)
    if set(payload) != {"d"}:
        raise ValueError("review batch fields do not match the strict schema")
    raw_decisions = payload["d"]
    if not isinstance(raw_decisions, list) or not all(
        isinstance(item, dict) for item in raw_decisions
    ):
        raise ValueError("review batch decisions must be JSON objects")
    decisions: list[AutoSplitReviewerDecision] = []
    for case_index, (review_case, item) in enumerate(
        zip(review_cases, raw_decisions, strict=True)
    ):
        if set(item) != set(_REVIEW_WIRE_FIELDS):
            raise ValueError("review batch item fields do not match the strict schema")
        observed_case_index = item["c"]
        observed_sense_index = item["s"]
        if (
            type(observed_case_index) is not int
            or type(observed_sense_index) is not int
            or observed_case_index != case_index
            or observed_sense_index != _selected_sense_index(review_case)
        ):
            raise ValueError("review batch case or sense identities changed order")
        domain_response: dict[str, object] = {
            "selected_sense_id": review_case.selected_sense_id,
        }
        domain_response.update(
            {
                domain_field: item[wire_field]
                for wire_field, domain_field in _REVIEW_WIRE_BOOLEAN_FIELDS
            }
        )
        decisions.append(
            parse_review_response(
                domain_response,
                expected_sense_ids=frozenset({review_case.selected_sense_id}),
            )
        )
    return tuple(decisions)


def parse_review_response(
    value: str | Mapping[str, object],
    *,
    expected_sense_ids: frozenset[str],
) -> AutoSplitReviewerDecision:
    payload = _mapping(value)
    if set(payload) != set(_FIELDS):
        raise ValueError("review response fields do not match the strict schema")
    if any(type(payload[field]) is not bool for field in _BOOLEAN_FIELDS):
        raise ValueError("review response decision fields must be booleans")
    selected = payload["selected_sense_id"]
    if not isinstance(selected, str) or selected not in expected_sense_ids:
        raise ValueError("review response selected an unknown sense")
    return AutoSplitReviewerDecision(
        accepted=_boolean(payload, "accepted"),
        selected_sense_id=selected,
        independent_lexeme=_boolean(payload, "independent_lexeme"),
        part_of_speech_match=_boolean(payload, "part_of_speech_match"),
        complete_clause=_boolean(payload, "complete_clause"),
        context_independent=_boolean(payload, "context_independent"),
        natural_enough=_boolean(payload, "natural_enough"),
        generalizable=_boolean(payload, "generalizable"),
        learner_useful=_boolean(payload, "learner_useful"),
    )


def evaluate_reviewer_decision(
    decision: AutoSplitReviewerDecision,
    *,
    expected_sense_id: str,
    identity_gate: AutoSplitGateCode,
) -> tuple[tuple[AutoSplitGateCode, ...], AutoSplitReasonCode | None]:
    """Map a strict reviewer decision to one named policy gate."""

    if identity_gate not in {
        AutoSplitGateCode.REVIEWER_A_IDENTITY_PASSED,
        AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,
    }:
        raise ValueError("reviewer identity gate must name reviewer A or B")
    if decision.selected_sense_id != expected_sense_id:
        return (), AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
    if not all(
        (
            decision.accepted,
            decision.independent_lexeme,
            decision.part_of_speech_match,
            decision.complete_clause,
            decision.context_independent,
            decision.natural_enough,
            decision.generalizable,
            decision.learner_useful,
        )
    ):
        return (), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
    return (identity_gate,), None


def _mapping(value: str | Mapping[str, object]) -> Mapping[str, object]:
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("review response is not valid JSON") from exc
        if not isinstance(decoded, dict):
            raise ValueError("review response must be a JSON object")
        return decoded
    return value


def _boolean(payload: Mapping[str, object], field: str) -> bool:
    value = payload[field]
    if type(value) is not bool:
        raise ValueError("review response decision fields must be booleans")
    return value


def _validate_review_family(
    review_cases: tuple[AutoSplitReviewCase, ...],
) -> None:
    if not review_cases:
        raise ValueError("review batch must contain at least one case")
    case_ids = tuple(review_case.case_id for review_case in review_cases)
    if any(not case_id for case_id in case_ids) or len(set(case_ids)) != len(case_ids):
        raise ValueError("review batch case identities must be non-empty and unique")
    first = review_cases[0]
    if any(
        review_case.term != first.term or review_case.senses != first.senses
        for review_case in review_cases[1:]
    ):
        raise ValueError("review batch cases must share one term and sense family")
    sense_ids = tuple(sense.sense_id for sense in first.senses)
    if any(not sense_id for sense_id in sense_ids) or len(set(sense_ids)) != len(
        sense_ids
    ):
        raise ValueError("review batch sense identities must be non-empty and unique")
    for review_case in review_cases:
        if review_case.selected_sense_id not in sense_ids:
            raise ValueError("review batch selected an unknown sense")
    sense_rank_pairs = tuple(
        (review_case.selected_sense_id, review_case.candidate_rank)
        for review_case in review_cases
    )
    if len(set(sense_rank_pairs)) != len(sense_rank_pairs):
        raise ValueError("review batch repeated a sense candidate rank")


def _selected_sense_index(review_case: AutoSplitReviewCase) -> int:
    return tuple(sense.sense_id for sense in review_case.senses).index(
        review_case.selected_sense_id
    )
