"""Frozen transformations and consistency checks for reviewer decisions."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace

from .identity import normalize_identity_text
from .models import (
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
)


REVIEW_TRANSFORMATIONS = (
    "exact_repeat",
    "sense_order_reversed",
    "sense_index_permuted",
    "unrelated_distractor",
)

_DISTRACTORS = (
    "另外，會議在星期三下午結束。",
    "據天氣預報，明天下午可能下雨。",
    "編輯附註：表格在下一頁繼續。",
)


def transformed_review_cases(
    review_case: AutoSplitReviewCase,
    *,
    seed: int,
) -> tuple[tuple[str, AutoSplitReviewCase], ...]:
    """Return the exact repeat and three deterministic invariants."""

    repeat = replace(review_case, case_id=f"{review_case.case_id}-repeat")
    reversed_case = replace(
        review_case,
        case_id=f"{review_case.case_id}-reversed",
        senses=tuple(reversed(review_case.senses)),
    )
    permuted = replace(
        review_case,
        case_id=f"{review_case.case_id}-permuted",
        senses=tuple(
            replace(sense, preview_order=index)
            for index, sense in enumerate(reversed(review_case.senses))
        ),
    )
    distractor = _select_distractor(review_case, seed)
    distracted_case = replace(
        review_case,
        case_id=f"{review_case.case_id}-distractor",
        candidate=replace(
            review_case.candidate,
            sentence=f"{review_case.candidate.sentence.rstrip()} {distractor}",
        ),
    )
    return tuple(
        zip(
            REVIEW_TRANSFORMATIONS,
            (repeat, reversed_case, permuted, distracted_case),
            strict=True,
        )
    )


def reviewer_signature(decision: AutoSplitReviewerDecision) -> tuple[object, ...]:
    """Return the decision fields that must remain invariant."""

    return (
        decision.accepted,
        decision.selected_sense_id,
        decision.independent_lexeme,
        decision.part_of_speech_match,
        decision.complete_clause,
        decision.context_independent,
        decision.natural_enough,
        decision.generalizable,
        decision.learner_useful,
    )


def evaluate_metamorphic_consistency(
    base: AutoSplitReviewerDecision,
    transformed: tuple[AutoSplitReviewerDecision, ...],
) -> tuple[tuple[AutoSplitGateCode, ...], AutoSplitReasonCode | None]:
    if len(transformed) != len(REVIEW_TRANSFORMATIONS):
        return (), AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
    signature = reviewer_signature(base)
    if any(reviewer_signature(value) != signature for value in transformed):
        return (), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
    return (AutoSplitGateCode.METAMORPHIC_POLICY_PASSED,), None


def target_absent_case(
    review_case: AutoSplitReviewCase,
) -> AutoSplitReviewCase:
    """Replace every known target surface for the negative control."""

    surfaces = {
        value
        for value in (
            review_case.term,
            review_case.candidate.matched_target,
            review_case.candidate.lookup_term,
        )
        if value
    }
    if not surfaces:
        raise ValueError("review case has no target surface")
    pattern = re.compile(
        "|".join(re.escape(value) for value in sorted(surfaces, key=len, reverse=True))
    )
    sentence, replacements = pattern.subn("該項", review_case.candidate.sentence)
    if replacements < 1 or any(value in sentence for value in surfaces):
        raise ValueError("target-absent transform did not remove every target")
    return replace(
        review_case,
        case_id=f"{review_case.case_id}-target-absent",
        candidate=replace(review_case.candidate, sentence=sentence),
    )


def target_absent_check(review_case: AutoSplitReviewCase) -> bool:
    transformed = target_absent_case(review_case)
    normalized = normalize_identity_text(transformed.candidate.sentence)
    return all(
        normalize_identity_text(surface) not in normalized
        for surface in (
            review_case.term,
            review_case.candidate.matched_target,
            review_case.candidate.lookup_term,
        )
        if surface
    )


def evaluate_target_absent_decision(
    decision: AutoSplitReviewerDecision,
    *,
    expected_sense_id: str,
) -> tuple[tuple[AutoSplitGateCode, ...], AutoSplitReasonCode | None]:
    """Require the exact negative-control signature from the reviewer."""

    if decision.selected_sense_id != expected_sense_id:
        return (), AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
    if any(
        (
            decision.accepted,
            decision.independent_lexeme,
        )
    ):
        return (), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
    return (AutoSplitGateCode.TARGET_ABSENT_CHECK_PASSED,), None


def _select_distractor(
    review_case: AutoSplitReviewCase,
    seed: int,
) -> str:
    ordered = sorted(
        _DISTRACTORS,
        key=lambda value: hashlib.sha256(
            f"{seed}\0{review_case.case_id}\0{value[0]}".encode()
        ).hexdigest(),
    )
    surfaces = (
        review_case.term,
        review_case.candidate.matched_target,
        review_case.candidate.lookup_term,
    )
    for chinese in ordered:
        if all(not surface or surface not in chinese for surface in surfaces):
            return chinese
    raise ValueError("no target-free distractor is available")
