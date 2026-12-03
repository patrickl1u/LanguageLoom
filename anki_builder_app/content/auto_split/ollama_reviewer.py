"""Pinned reviewer, critic, and metamorphic sequence over Ollama ports."""

from __future__ import annotations

import time
from collections.abc import Mapping

from anki_builder_app.content.llm.ollama import OllamaChatClient

from .metamorphic_policy import (
    REVIEW_TRANSFORMATIONS,
    evaluate_metamorphic_consistency,
    evaluate_target_absent_decision,
    target_absent_case,
    target_absent_check,
    transformed_review_cases,
)
from .models import (
    AutoSplitCandidateReviewOutcome,
    AutoSplitGateCode,
    AutoSplitQualificationSemanticFailureCount,
    AutoSplitQualificationSemanticOperation,
    AutoSplitQualificationSemanticPredicate,
    AutoSplitQualificationStage,
    AutoSplitQualificationStageTrace,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
    AutoSplitSemanticCriticDecision,
)
from .policy_release import AutoSplitPolicyRelease
from .ports import AutoSplitQualificationTraceSink
from .review_contract import (
    REVIEW_BATCH_WIRE_LEGEND,
    build_review_batch_prompt,
    evaluate_reviewer_decision,
    parse_review_batch_response,
    review_batch_response_json_schema,
)
from .semantic_critic_contract import (
    SEMANTIC_CRITIC_BATCH_WIRE_LEGEND,
    build_semantic_critic_batch_prompt,
    evaluate_semantic_critic_decision,
    parse_semantic_critic_batch_response,
    semantic_critic_batch_response_json_schema,
)


class OllamaAutoSplitIdentityMismatchError(RuntimeError):
    """Raised when Ollama does not expose the policy's exact model digest."""


class OllamaAutoSplitInvalidResponseError(RuntimeError):
    """Raised when strict structured reviewer output is malformed."""


_REVIEWER_SHARED_RUBRIC = (
    "Apply the frozen Auto-Split review contract independently to every case's "
    "selected sense. Judge every boolean by its own rule; never copy accepted "
    "into the other fields, and one failed field does not make unrelated fields "
    "false. independent_lexeme means the matched target expresses the supplied "
    "dictionary word, not merely a boundary accident or an inseparable substring "
    "of a different lexicalized word; ordinary modification or being the head of "
    "a larger phrase does not by itself fail. part_of_speech_match means that the "
    "target's Chinese role matches the selected sense's part of speech. "
    "complete_clause means a grammatically complete learner example, not a "
    "heading, clipped fragment, or dangling clause; normal Chinese subject or "
    "topic omission is allowed when the proposition is otherwise complete. "
    "context_independent means no missing adjacent discourse is needed to "
    "understand the target use; ordinary pronouns or recoverable topics do not by "
    "themselves fail. natural_enough means plausible grammatical modern Chinese, "
    "not stylistic perfection. generalizable "
    "means the target demonstrates the lexical sense beyond only a proper name, "
    "citation label, opaque fixed expression, or different lexicalized word. "
    "learner_useful means the example gives enough context to recognize the "
    "selected sense; an ordinary simple example can be useful. Judge the target "
    "independently of sense-list order and ignore unrelated added clauses. "
    "accepted is true exactly when the selected sense is the unique supported "
    "sense and every boolean quality field is true. "
    f"{REVIEW_BATCH_WIRE_LEGEND} Return only the supplied JSON schema."
)
REVIEWER_B_SYSTEM_PROMPT = (
    "Reviewer B uses the contrast-first method: compare every supplied sense in "
    "canonical order, identify the unique best contextual match, and only then "
    "decide whether the selected sense survives. "
    f"{_REVIEWER_SHARED_RUBRIC}"
)
REVIEWER_A_SYSTEM_PROMPT = (
    "Reviewer A uses the literal-evidence-first method: start from the exact "
    "matched target and its role in the Chinese sentence, determine the "
    "contextual meaning, and only then contrast every "
    "supplied sense. "
    f"{_REVIEWER_SHARED_RUBRIC}"
)
TARGET_ABSENT_REVIEWER_SYSTEM_PROMPT = (
    "The target-absence reviewer applies the shared quality rubric to a negative "
    "control. "
    f"{_REVIEWER_SHARED_RUBRIC} "
    "Verify literal target presence from the candidate fields themselves. "
    "candidate.matched_target names the exact literal surface that must occur "
    "in candidate.sentence; the metadata does not prove that it occurs. "
    "Term metadata, sense metadata, pronouns, and paraphrases never substitute "
    "for that literal occurrence in the sentence. "
    "If that literal surface is absent from candidate.sentence, accepted and "
    "independent_lexeme must be false."
)
CRITIC_SYSTEM_PROMPT = (
    "Apply the frozen Auto-Split critic contract independently to every case. "
    f"{SEMANTIC_CRITIC_BATCH_WIRE_LEGEND} "
    "Return only the supplied JSON schema."
)

_METAMORPHIC_OPERATION_BY_NAME = {
    "exact_repeat": (
        AutoSplitQualificationSemanticOperation.METAMORPHIC_EXACT_REPEAT
    ),
    "sense_order_reversed": (
        AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_ORDER_REVERSED
    ),
    "sense_index_permuted": (
        AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_INDEX_PERMUTED
    ),
    "unrelated_distractor": (
        AutoSplitQualificationSemanticOperation.METAMORPHIC_UNRELATED_DISTRACTOR
    ),
}


class UnavailableAutoSplitCandidateReviewer:
    """Fail without transport when no dedicated Ollama endpoint is configured."""

    def verify_model(self, *, deadline_monotonic: float) -> None:
        raise OllamaAutoSplitIdentityMismatchError(
            "the dedicated Auto-Split Ollama endpoint is not configured"
        )

    def preload_model(self, *, deadline_monotonic: float) -> None:
        raise OllamaAutoSplitIdentityMismatchError(
            "the dedicated Auto-Split Ollama endpoint is not configured"
        )

    def review_many(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        *,
        deadline_monotonic: float,
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del review_cases, deadline_monotonic
        raise OllamaAutoSplitIdentityMismatchError(
            "the dedicated Auto-Split Ollama endpoint is not configured"
        )


class OllamaAutoSplitCandidateReviewer:
    """Execute the exact two-reviewer, two-critic frozen policy sequence."""

    def __init__(
        self,
        client: OllamaChatClient,
        release: AutoSplitPolicyRelease,
        qualification_trace_sink: AutoSplitQualificationTraceSink,
        *,
        unload_after_review: bool = True,
    ) -> None:
        self.client = client
        self.release = release
        self.qualification_trace_sink = qualification_trace_sink
        self.unload_after_review = unload_after_review

    def verify_model(self, *, deadline_monotonic: float) -> None:
        identity = self.client.model_identity(
            self.release.model_name,
            timeout_seconds=_remaining(deadline_monotonic),
            deadline_monotonic=deadline_monotonic,
        )
        if (
            identity.name != self.release.model_name
            or identity.digest != self.release.model_digest
        ):
            raise OllamaAutoSplitIdentityMismatchError(
                "the Ollama model identity does not match the policy release"
            )

    def preload_model(self, *, deadline_monotonic: float) -> None:
        """Load the verified model before a latency-bounded family starts."""

        self.client.preload(
            operation="auto_split_model_preload",
            model=self.release.model_name,
            options=_options(
                self.release.reviewer_options,
                seed=self.release.reviewer_b_seed,
                num_ctx=self.release.reviewer_context_size,
            ),
            timeout_seconds=_remaining(deadline_monotonic),
            deadline_monotonic=deadline_monotonic,
        )

    def review_many(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        *,
        deadline_monotonic: float,
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        build_review_batch_prompt(review_cases)
        operation_deadline_monotonic = (
            deadline_monotonic - self.release.ollama_unload_reserve_seconds
        )
        completed: dict[str, list[AutoSplitGateCode]] = {
            review_case.case_id: [] for review_case in review_cases
        }
        outcomes: dict[str, AutoSplitCandidateReviewOutcome] = {}
        active = review_cases
        reviewer_a_by_case: dict[str, AutoSplitReviewerDecision] = {}
        unload_operation = "auto_split_unload_after_failure"
        try:
            entered = active
            reviewer_b = self._reviewers_by_candidate_rank(
                active,
                operation="auto_split_reviewer_b",
                seed=self.release.reviewer_b_seed,
                deadline_monotonic=operation_deadline_monotonic,
                system_prompt=REVIEWER_B_SYSTEM_PROMPT,
            )
            semantic_failure_counts = _reviewer_false_failure_counts(
                AutoSplitQualificationSemanticOperation.REVIEWER_B,
                reviewer_b,
            )
            active = _apply_reviewer_stage(
                active,
                reviewer_b,
                identity_gate=AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,
                completed=completed,
                outcomes=outcomes,
            )
            self._record_stage(
                AutoSplitQualificationStage.REVIEWER_B,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=semantic_failure_counts,
            )

            entered = active
            semantic_failure_counts = ()
            if active:
                active_reviewer_b = tuple(
                    decision
                    for review_case, decision in zip(
                        review_cases, reviewer_b, strict=True
                    )
                    if review_case in active
                )
                first_critic = self._critics_by_candidate_rank(
                    active,
                    active_reviewer_b,
                    operation="auto_split_first_critic",
                    seed=self.release.first_critic_seed,
                    deadline_monotonic=operation_deadline_monotonic,
                )
                semantic_failure_counts = _critic_false_failure_counts(
                    AutoSplitQualificationSemanticOperation.FIRST_CRITIC,
                    first_critic,
                )
                active = _apply_critic_stage(
                    active,
                    first_critic,
                    confirmation_gate=(
                        AutoSplitGateCode.SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED
                    ),
                    completed=completed,
                    outcomes=outcomes,
                )
            self._record_stage(
                AutoSplitQualificationStage.FIRST_CRITIC,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=semantic_failure_counts,
            )

            entered = active
            semantic_failure_counts = ()
            if active:
                reviewer_a = self._reviewers_by_candidate_rank(
                    active,
                    operation="auto_split_reviewer_a",
                    seed=self.release.reviewer_a_seed,
                    deadline_monotonic=operation_deadline_monotonic,
                    system_prompt=REVIEWER_A_SYSTEM_PROMPT,
                )
                reviewer_a_by_case.update(
                    (review_case.case_id, decision)
                    for review_case, decision in zip(
                        active, reviewer_a, strict=True
                    )
                )
                semantic_failure_counts = _reviewer_false_failure_counts(
                    AutoSplitQualificationSemanticOperation.REVIEWER_A,
                    reviewer_a,
                )
                active = _apply_reviewer_stage(
                    active,
                    reviewer_a,
                    identity_gate=AutoSplitGateCode.REVIEWER_A_IDENTITY_PASSED,
                    completed=completed,
                    outcomes=outcomes,
                )
            self._record_stage(
                AutoSplitQualificationStage.REVIEWER_A,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=semantic_failure_counts,
            )

            entered = active
            metamorphic_failure_counts: list[
                AutoSplitQualificationSemanticFailureCount
            ] = []
            if active:
                transformed_by_case = {
                    review_case.case_id: transformed_review_cases(
                        review_case,
                        seed=self.release.metamorphic_seed,
                    )
                    for review_case in active
                }
                metamorphic_by_case: dict[
                    str, list[AutoSplitReviewerDecision]
                ] = {review_case.case_id: [] for review_case in active}
                for index, name in enumerate(REVIEW_TRANSFORMATIONS):
                    transformed_cases = tuple(
                        transformed_by_case[review_case.case_id][index][1]
                        for review_case in active
                    )
                    transformed_decisions = self._reviewers_by_candidate_rank(
                        transformed_cases,
                        operation=f"auto_split_metamorphic_{name}",
                        seed=self.release.metamorphic_seed,
                        deadline_monotonic=operation_deadline_monotonic,
                        system_prompt=REVIEWER_A_SYSTEM_PROMPT,
                    )
                    metamorphic_failure_counts.extend(
                        _reviewer_mismatch_failure_counts(
                            _METAMORPHIC_OPERATION_BY_NAME[name],
                            tuple(
                                reviewer_a_by_case[review_case.case_id]
                                for review_case in active
                            ),
                            transformed_decisions,
                        )
                    )
                    for review_case, decision in zip(
                        active, transformed_decisions, strict=True
                    ):
                        metamorphic_by_case[review_case.case_id].append(decision)
                surviving: list[AutoSplitReviewCase] = []
                for review_case in active:
                    gates, reason = evaluate_metamorphic_consistency(
                        reviewer_a_by_case[review_case.case_id],
                        tuple(metamorphic_by_case[review_case.case_id]),
                    )
                    if reason is not None:
                        outcomes[review_case.case_id] = (
                            AutoSplitCandidateReviewOutcome(
                                False,
                                reason_code=reason,
                            )
                        )
                    else:
                        completed[review_case.case_id].extend(gates)
                        surviving.append(review_case)
                active = tuple(surviving)
            self._record_stage(
                AutoSplitQualificationStage.METAMORPHIC,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=_sorted_semantic_failure_counts(
                    metamorphic_failure_counts
                ),
            )

            entered = active
            semantic_failure_counts = ()
            if active:
                absent_cases: list[AutoSplitReviewCase] = []
                absent_base_cases: list[AutoSplitReviewCase] = []
                for review_case in active:
                    if not target_absent_check(review_case):
                        outcomes[review_case.case_id] = (
                            AutoSplitCandidateReviewOutcome(
                                False,
                                reason_code=(
                                    AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
                                ),
                            )
                        )
                        continue
                    absent_base_cases.append(review_case)
                    absent_cases.append(target_absent_case(review_case))
                active = tuple(absent_base_cases)
                if active:
                    absent_decisions = self._reviewers_by_candidate_rank(
                        tuple(absent_cases),
                        operation="auto_split_target_absent",
                        seed=self.release.metamorphic_seed,
                        deadline_monotonic=operation_deadline_monotonic,
                        system_prompt=TARGET_ABSENT_REVIEWER_SYSTEM_PROMPT,
                    )
                    semantic_failure_counts = (
                        _target_absent_unexpected_failure_counts(
                            absent_decisions
                        )
                    )
                    surviving = []
                    for review_case, absent in zip(
                        active, absent_decisions, strict=True
                    ):
                        gates, reason = evaluate_target_absent_decision(
                            absent,
                            expected_sense_id=review_case.selected_sense_id,
                        )
                        if reason is AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE:
                            raise ValueError(
                                "target-absent review changed the selected sense"
                            )
                        if reason is not None:
                            outcomes[review_case.case_id] = (
                                AutoSplitCandidateReviewOutcome(
                                    False,
                                    reason_code=reason,
                                )
                            )
                        else:
                            completed[review_case.case_id].extend(gates)
                            surviving.append(review_case)
                    active = tuple(surviving)
            self._record_stage(
                AutoSplitQualificationStage.TARGET_ABSENT,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=semantic_failure_counts,
            )

            entered = active
            semantic_failure_counts = ()
            if active:
                consensus = self._critics_by_candidate_rank(
                    active,
                    tuple(
                        reviewer_a_by_case[review_case.case_id]
                        for review_case in active
                    ),
                    operation="auto_split_consensus_critic",
                    seed=self.release.consensus_critic_seed,
                    deadline_monotonic=operation_deadline_monotonic,
                )
                semantic_failure_counts = _critic_false_failure_counts(
                    AutoSplitQualificationSemanticOperation.CONSENSUS,
                    consensus,
                )
                active = _apply_critic_stage(
                    active,
                    consensus,
                    confirmation_gate=(
                        AutoSplitGateCode.SEMANTIC_CRITIC_CONSENSUS_PASSED
                    ),
                    completed=completed,
                    outcomes=outcomes,
                )
            self._record_stage(
                AutoSplitQualificationStage.CONSENSUS,
                entered=entered,
                survived=active,
                outcomes=outcomes,
                semantic_failure_counts=semantic_failure_counts,
            )

            for review_case in active:
                outcomes[review_case.case_id] = AutoSplitCandidateReviewOutcome(
                    True,
                    tuple(completed[review_case.case_id]),
                )
            unload_operation = "auto_split_unload_complete"
            return tuple(outcomes[review_case.case_id] for review_case in review_cases)
        except ValueError as exc:
            raise OllamaAutoSplitInvalidResponseError(
                "Ollama returned an invalid Auto-Split response"
            ) from exc
        finally:
            self._unload(unload_operation, deadline_monotonic)

    def _record_stage(
        self,
        stage: AutoSplitQualificationStage,
        *,
        entered: tuple[AutoSplitReviewCase, ...],
        survived: tuple[AutoSplitReviewCase, ...],
        outcomes: dict[str, AutoSplitCandidateReviewOutcome],
        semantic_failure_counts: tuple[
            AutoSplitQualificationSemanticFailureCount, ...
        ],
    ) -> None:
        survived_case_ids = {review_case.case_id for review_case in survived}
        reasons = tuple(
            _required_rejection_reason(outcomes[review_case.case_id])
            for review_case in entered
            if review_case.case_id not in survived_case_ids
        )
        reason_counts = tuple(
            (reason, reasons.count(reason))
            for reason in sorted(set(reasons), key=lambda value: value.value)
        )
        self.qualification_trace_sink.record(
            AutoSplitQualificationStageTrace(
                stage,
                len(entered),
                len(survived),
                len(reasons),
                reason_counts,
                semantic_failure_counts,
            )
        )

    def _reviewers(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        *,
        operation: str,
        seed: int,
        deadline_monotonic: float,
        system_prompt: str,
    ) -> tuple[AutoSplitReviewerDecision, ...]:
        value = self.client.schema_chat(
            operation=operation,
            model=self.release.model_name,
            messages=(
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": build_review_batch_prompt(review_cases),
                },
            ),
            schema=review_batch_response_json_schema(review_cases),
            options=_options(
                self.release.reviewer_options,
                seed=seed,
                num_ctx=self.release.reviewer_context_size,
            ),
            timeout_seconds=_remaining(deadline_monotonic),
            deadline_monotonic=deadline_monotonic,
        )
        return parse_review_batch_response(value, review_cases=review_cases)

    def _reviewers_by_candidate_rank(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        *,
        operation: str,
        seed: int,
        deadline_monotonic: float,
        system_prompt: str,
    ) -> tuple[AutoSplitReviewerDecision, ...]:
        """Keep fallback examples from changing primary reviewer decisions."""

        decisions_by_case_id: dict[str, AutoSplitReviewerDecision] = {}
        ranks = sorted({review_case.candidate_rank for review_case in review_cases})
        for rank in ranks:
            tier = tuple(
                review_case
                for review_case in review_cases
                if review_case.candidate_rank == rank
            )
            tier_decisions = self._reviewers(
                tier,
                operation=operation,
                seed=seed,
                deadline_monotonic=deadline_monotonic,
                system_prompt=system_prompt,
            )
            decisions_by_case_id.update(
                (review_case.case_id, decision)
                for review_case, decision in zip(
                    tier, tier_decisions, strict=True
                )
            )
        return tuple(
            decisions_by_case_id[review_case.case_id]
            for review_case in review_cases
        )

    def _critics(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        reviewers: tuple[AutoSplitReviewerDecision, ...],
        *,
        operation: str,
        seed: int,
        deadline_monotonic: float,
    ) -> tuple[AutoSplitSemanticCriticDecision, ...]:
        value = self.client.schema_chat(
            operation=operation,
            model=self.release.model_name,
            messages=(
                {
                    "role": "system",
                    "content": CRITIC_SYSTEM_PROMPT,
                },
                {
                    "role": "user",
                    "content": build_semantic_critic_batch_prompt(
                        review_cases,
                        reviewers,
                    ),
                },
            ),
            schema=semantic_critic_batch_response_json_schema(review_cases),
            options=_options(
                self.release.critic_options,
                seed=seed,
                num_ctx=self.release.critic_context_size,
            ),
            timeout_seconds=_remaining(deadline_monotonic),
            deadline_monotonic=deadline_monotonic,
        )
        return parse_semantic_critic_batch_response(
            value,
            review_cases=review_cases,
        )

    def _critics_by_candidate_rank(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        reviewers: tuple[AutoSplitReviewerDecision, ...],
        *,
        operation: str,
        seed: int,
        deadline_monotonic: float,
    ) -> tuple[AutoSplitSemanticCriticDecision, ...]:
        """Keep fallback examples from changing any primary critic decision."""

        reviewer_by_case_id = {
            review_case.case_id: reviewer
            for review_case, reviewer in zip(review_cases, reviewers, strict=True)
        }
        decisions_by_case_id: dict[str, AutoSplitSemanticCriticDecision] = {}
        ranks = sorted({review_case.candidate_rank for review_case in review_cases})
        for rank in ranks:
            tier = tuple(
                review_case
                for review_case in review_cases
                if review_case.candidate_rank == rank
            )
            tier_decisions = self._critics(
                tier,
                tuple(reviewer_by_case_id[review_case.case_id] for review_case in tier),
                operation=operation,
                seed=seed,
                deadline_monotonic=deadline_monotonic,
            )
            decisions_by_case_id.update(
                (review_case.case_id, decision)
                for review_case, decision in zip(tier, tier_decisions, strict=True)
            )
        return tuple(
            decisions_by_case_id[review_case.case_id]
            for review_case in review_cases
        )

    def _unload(self, operation: str, deadline_monotonic: float) -> None:
        # Shared-service diagnostics must not evict the serving model, including
        # from the finally block after a failed or interrupted review.
        if not self.unload_after_review:
            return
        self.client.unload(
            operation=operation,
            model=self.release.model_name,
            timeout_seconds=_remaining(deadline_monotonic),
            deadline_monotonic=deadline_monotonic,
        )


def _reviewer_predicates(
    decision: AutoSplitReviewerDecision,
) -> tuple[tuple[AutoSplitQualificationSemanticPredicate, bool], ...]:
    return (
        (AutoSplitQualificationSemanticPredicate.ACCEPTED, decision.accepted),
        (
            AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
            decision.independent_lexeme,
        ),
        (
            AutoSplitQualificationSemanticPredicate.PART_OF_SPEECH_MATCH,
            decision.part_of_speech_match,
        ),
        (
            AutoSplitQualificationSemanticPredicate.COMPLETE_CLAUSE,
            decision.complete_clause,
        ),
        (
            AutoSplitQualificationSemanticPredicate.CONTEXT_INDEPENDENT,
            decision.context_independent,
        ),
        (
            AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
            decision.natural_enough,
        ),
        (
            AutoSplitQualificationSemanticPredicate.GENERALIZABLE,
            decision.generalizable,
        ),
        (
            AutoSplitQualificationSemanticPredicate.LEARNER_USEFUL,
            decision.learner_useful,
        ),
    )


def _critic_predicates(
    decision: AutoSplitSemanticCriticDecision,
) -> tuple[tuple[AutoSplitQualificationSemanticPredicate, bool], ...]:
    return (
        (AutoSplitQualificationSemanticPredicate.CONFIRMED, decision.confirmed),
        (
            AutoSplitQualificationSemanticPredicate.EXAMPLE_QUALITY_CONFIRMED,
            decision.example_quality_confirmed,
        ),
        (
            AutoSplitQualificationSemanticPredicate.IDENTITY_ALIGNMENT_CONFIRMED,
            decision.identity_alignment_confirmed,
        ),
    )


def _reviewer_false_failure_counts(
    operation: AutoSplitQualificationSemanticOperation,
    decisions: tuple[AutoSplitReviewerDecision, ...],
) -> tuple[AutoSplitQualificationSemanticFailureCount, ...]:
    counts = []
    for predicate, _ in _reviewer_predicates(decisions[0]):
        count = sum(
            not dict(_reviewer_predicates(decision))[predicate]
            for decision in decisions
        )
        if count:
            counts.append(
                AutoSplitQualificationSemanticFailureCount(
                    operation,
                    predicate,
                    count,
                )
            )
    return _sorted_semantic_failure_counts(counts)


def _critic_false_failure_counts(
    operation: AutoSplitQualificationSemanticOperation,
    decisions: tuple[AutoSplitSemanticCriticDecision, ...],
) -> tuple[AutoSplitQualificationSemanticFailureCount, ...]:
    counts = []
    for predicate, _ in _critic_predicates(decisions[0]):
        count = sum(
            not dict(_critic_predicates(decision))[predicate]
            for decision in decisions
        )
        if count:
            counts.append(
                AutoSplitQualificationSemanticFailureCount(
                    operation,
                    predicate,
                    count,
                )
            )
    return _sorted_semantic_failure_counts(counts)


def _reviewer_mismatch_failure_counts(
    operation: AutoSplitQualificationSemanticOperation,
    base_decisions: tuple[AutoSplitReviewerDecision, ...],
    transformed_decisions: tuple[AutoSplitReviewerDecision, ...],
) -> tuple[AutoSplitQualificationSemanticFailureCount, ...]:
    counts = []
    for predicate, _ in _reviewer_predicates(base_decisions[0]):
        count = sum(
            dict(_reviewer_predicates(base))[predicate]
            != dict(_reviewer_predicates(transformed))[predicate]
            for base, transformed in zip(
                base_decisions,
                transformed_decisions,
                strict=True,
            )
        )
        if count:
            counts.append(
                AutoSplitQualificationSemanticFailureCount(
                    operation,
                    predicate,
                    count,
                )
            )
    return _sorted_semantic_failure_counts(counts)


def _target_absent_unexpected_failure_counts(
    decisions: tuple[AutoSplitReviewerDecision, ...],
) -> tuple[AutoSplitQualificationSemanticFailureCount, ...]:
    expected_false = frozenset(
        {
            AutoSplitQualificationSemanticPredicate.ACCEPTED,
            AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
        }
    )
    counts = []
    for predicate in sorted(expected_false, key=lambda value: value.value):
        count = sum(
            dict(_reviewer_predicates(decision))[predicate]
            for decision in decisions
        )
        if count:
            counts.append(
                AutoSplitQualificationSemanticFailureCount(
                    AutoSplitQualificationSemanticOperation.TARGET_ABSENT,
                    predicate,
                    count,
                )
            )
    return tuple(counts)


def _sorted_semantic_failure_counts(
    values: list[AutoSplitQualificationSemanticFailureCount],
) -> tuple[AutoSplitQualificationSemanticFailureCount, ...]:
    return tuple(
        sorted(
            values,
            key=lambda value: (value.operation.value, value.predicate.value),
        )
    )


def _apply_reviewer_stage(
    review_cases: tuple[AutoSplitReviewCase, ...],
    decisions: tuple[AutoSplitReviewerDecision, ...],
    *,
    identity_gate: AutoSplitGateCode,
    completed: dict[str, list[AutoSplitGateCode]],
    outcomes: dict[str, AutoSplitCandidateReviewOutcome],
) -> tuple[AutoSplitReviewCase, ...]:
    surviving: list[AutoSplitReviewCase] = []
    for review_case, decision in zip(review_cases, decisions, strict=True):
        gates, reason = evaluate_reviewer_decision(
            decision,
            expected_sense_id=review_case.selected_sense_id,
            identity_gate=identity_gate,
        )
        if reason is not None:
            outcomes[review_case.case_id] = AutoSplitCandidateReviewOutcome(
                False,
                reason_code=reason,
            )
        else:
            completed[review_case.case_id].extend(gates)
            surviving.append(review_case)
    return tuple(surviving)


def _apply_critic_stage(
    review_cases: tuple[AutoSplitReviewCase, ...],
    decisions: tuple[AutoSplitSemanticCriticDecision, ...],
    *,
    confirmation_gate: AutoSplitGateCode,
    completed: dict[str, list[AutoSplitGateCode]],
    outcomes: dict[str, AutoSplitCandidateReviewOutcome],
) -> tuple[AutoSplitReviewCase, ...]:
    surviving: list[AutoSplitReviewCase] = []
    for review_case, decision in zip(review_cases, decisions, strict=True):
        gates, reason = evaluate_semantic_critic_decision(
            decision,
            expected_sense_id=review_case.selected_sense_id,
            confirmation_gate=confirmation_gate,
        )
        if reason is not None:
            outcomes[review_case.case_id] = AutoSplitCandidateReviewOutcome(
                False,
                reason_code=reason,
            )
        else:
            completed[review_case.case_id].extend(gates)
            surviving.append(review_case)
    return tuple(surviving)


def _options(
    values: tuple[tuple[str, float | int], ...],
    *,
    seed: int,
    num_ctx: int,
) -> Mapping[str, float | int]:
    return {**dict(values), "seed": seed, "num_ctx": num_ctx}


def _remaining(deadline_monotonic: float) -> float:
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Auto-Split Ollama deadline exceeded")
    return remaining


def _required_rejection_reason(
    outcome: AutoSplitCandidateReviewOutcome,
) -> AutoSplitReasonCode:
    if outcome.accepted or outcome.reason_code is None:
        raise ValueError("Auto-Split rejected outcome lacks a reason code")
    return outcome.reason_code
