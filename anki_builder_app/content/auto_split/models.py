"""Immutable values shared by the Auto-Split policy boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class AutoSplitProposalStatus(StrEnum):
    READY = "ready"
    ABSTAINED = "abstained"
    FAILED = "failed"


class AutoSplitReasonCode(StrEnum):
    NOT_CHINESE = "not_chinese"
    ALTERNATE_FORM_PATCH = "alternate_form_patch"
    CHARACTER_POS_DISABLED = "character_pos_disabled"
    NOT_MULTI_SENSE = "not_multi_sense"
    INVALID_REQUEST = "invalid_request"
    DUPLICATE_SENSE_IDENTITY = "duplicate_sense_identity"
    NO_CORPUS_CANDIDATE = "no_corpus_candidate"
    SENTENCE_QUALITY_REJECTED = "sentence_quality_rejected"
    BOUNDARY_REJECTED = "boundary_rejected"
    POS_REJECTED = "pos_rejected"
    SEMANTIC_REVIEWER_VETO = "semantic_reviewer_veto"
    # Legacy-only values remain parseable so stale cache documents fail closed
    # through their versioned keys instead of becoming undecodable JSON.
    PAIRED_TRANSLATION_REVIEWER_VETO = "paired_translation_reviewer_veto"
    SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO = (
        "semantic_critic_example_quality_veto"
    )
    MANUAL_REVIEW_REQUIRED = "manual_review_required"
    REVIEWED_CANDIDATES_EXHAUSTED = "reviewed_candidates_exhausted"
    DUPLICATE_SIBLING_SENTENCE = "duplicate_sibling_sentence"
    INSUFFICIENT_ACCEPTED_SENSES = "insufficient_accepted_senses"
    POLICY_UNATTESTED = "policy_unattested"
    NOT_ALLOWED = "not_allowed"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    PROVIDER_BUSY = "provider_busy"
    CORPUS_UNAVAILABLE = "corpus_unavailable"
    HANLP_UNAVAILABLE = "hanlp_unavailable"
    OLLAMA_UNAVAILABLE = "ollama_unavailable"
    CORPUS_IDENTITY_MISMATCH = "corpus_identity_mismatch"
    HANLP_IDENTITY_MISMATCH = "hanlp_identity_mismatch"
    OLLAMA_IDENTITY_MISMATCH = "ollama_identity_mismatch"
    INVALID_PROVIDER_RESPONSE = "invalid_provider_response"


AUTO_SPLIT_CONTENT_ABSTENTION_REASONS = frozenset(
    {
        AutoSplitReasonCode.NO_CORPUS_CANDIDATE,
        AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED,
        AutoSplitReasonCode.BOUNDARY_REJECTED,
        AutoSplitReasonCode.POS_REJECTED,
        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
        AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
        AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE,
    }
)


class AutoSplitQualificationStage(StrEnum):
    CANDIDATE_SCREEN = "candidate_screen"
    REVIEWER_B = "reviewer_b"
    FIRST_CRITIC = "first_critic"
    REVIEWER_A = "reviewer_a"
    METAMORPHIC = "metamorphic"
    TARGET_ABSENT = "target_absent"
    CONSENSUS = "consensus"
    PROPOSAL = "proposal"


class AutoSplitQualificationSemanticOperation(StrEnum):
    REVIEWER_B = "reviewer_b"
    FIRST_CRITIC = "first_critic"
    REVIEWER_A = "reviewer_a"
    METAMORPHIC_EXACT_REPEAT = "metamorphic_exact_repeat"
    METAMORPHIC_SENSE_INDEX_PERMUTED = "metamorphic_sense_index_permuted"
    METAMORPHIC_SENSE_ORDER_REVERSED = "metamorphic_sense_order_reversed"
    METAMORPHIC_UNRELATED_DISTRACTOR = "metamorphic_unrelated_distractor"
    TARGET_ABSENT = "target_absent"
    CONSENSUS = "consensus"


class AutoSplitQualificationSemanticPredicate(StrEnum):
    ACCEPTED = "accepted"
    COMPLETE_CLAUSE = "complete_clause"
    CONFIRMED = "confirmed"
    CONTEXT_INDEPENDENT = "context_independent"
    EXAMPLE_QUALITY_CONFIRMED = "example_quality_confirmed"
    GENERALIZABLE = "generalizable"
    IDENTITY_ALIGNMENT_CONFIRMED = "identity_alignment_confirmed"
    INDEPENDENT_LEXEME = "independent_lexeme"
    LEARNER_USEFUL = "learner_useful"
    NATURAL_ENOUGH = "natural_enough"
    PART_OF_SPEECH_MATCH = "part_of_speech_match"


_REVIEWER_SEMANTIC_PREDICATES = frozenset(
    {
        AutoSplitQualificationSemanticPredicate.ACCEPTED,
        AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
        AutoSplitQualificationSemanticPredicate.PART_OF_SPEECH_MATCH,
        AutoSplitQualificationSemanticPredicate.COMPLETE_CLAUSE,
        AutoSplitQualificationSemanticPredicate.CONTEXT_INDEPENDENT,
        AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
        AutoSplitQualificationSemanticPredicate.GENERALIZABLE,
        AutoSplitQualificationSemanticPredicate.LEARNER_USEFUL,
    }
)
_CRITIC_SEMANTIC_PREDICATES = frozenset(
    {
        AutoSplitQualificationSemanticPredicate.CONFIRMED,
        AutoSplitQualificationSemanticPredicate.EXAMPLE_QUALITY_CONFIRMED,
        AutoSplitQualificationSemanticPredicate.IDENTITY_ALIGNMENT_CONFIRMED,
    }
)
_TARGET_ABSENT_SEMANTIC_PREDICATES = frozenset(
    {
        AutoSplitQualificationSemanticPredicate.ACCEPTED,
        AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
    }
)
_SEMANTIC_PREDICATES_BY_OPERATION = {
    operation: _REVIEWER_SEMANTIC_PREDICATES
    for operation in (
        AutoSplitQualificationSemanticOperation.REVIEWER_B,
        AutoSplitQualificationSemanticOperation.REVIEWER_A,
        AutoSplitQualificationSemanticOperation.METAMORPHIC_EXACT_REPEAT,
        AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_INDEX_PERMUTED,
        AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_ORDER_REVERSED,
        AutoSplitQualificationSemanticOperation.METAMORPHIC_UNRELATED_DISTRACTOR,
    )
}
_SEMANTIC_PREDICATES_BY_OPERATION.update(
    {
        AutoSplitQualificationSemanticOperation.FIRST_CRITIC: (
            _CRITIC_SEMANTIC_PREDICATES
        ),
        AutoSplitQualificationSemanticOperation.TARGET_ABSENT: (
            _TARGET_ABSENT_SEMANTIC_PREDICATES
        ),
        AutoSplitQualificationSemanticOperation.CONSENSUS: (
            _CRITIC_SEMANTIC_PREDICATES
        ),
    }
)
_SEMANTIC_OPERATIONS_BY_STAGE = {
    AutoSplitQualificationStage.REVIEWER_B: frozenset(
        {AutoSplitQualificationSemanticOperation.REVIEWER_B}
    ),
    AutoSplitQualificationStage.FIRST_CRITIC: frozenset(
        {AutoSplitQualificationSemanticOperation.FIRST_CRITIC}
    ),
    AutoSplitQualificationStage.REVIEWER_A: frozenset(
        {AutoSplitQualificationSemanticOperation.REVIEWER_A}
    ),
    AutoSplitQualificationStage.METAMORPHIC: frozenset(
        {
            AutoSplitQualificationSemanticOperation.METAMORPHIC_EXACT_REPEAT,
            AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_INDEX_PERMUTED,
            AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_ORDER_REVERSED,
            AutoSplitQualificationSemanticOperation.METAMORPHIC_UNRELATED_DISTRACTOR,
        }
    ),
    AutoSplitQualificationStage.TARGET_ABSENT: frozenset(
        {AutoSplitQualificationSemanticOperation.TARGET_ABSENT}
    ),
    AutoSplitQualificationStage.CONSENSUS: frozenset(
        {AutoSplitQualificationSemanticOperation.CONSENSUS}
    ),
}


@dataclass(frozen=True, slots=True)
class AutoSplitQualificationSemanticFailureCount:
    """One anonymous aggregate failure of a closed semantic predicate."""

    operation: AutoSplitQualificationSemanticOperation
    predicate: AutoSplitQualificationSemanticPredicate
    count: int

    def __post_init__(self) -> None:
        if not isinstance(self.operation, AutoSplitQualificationSemanticOperation):
            raise ValueError("Auto-Split qualification operation is not closed")
        if not isinstance(self.predicate, AutoSplitQualificationSemanticPredicate):
            raise ValueError("Auto-Split qualification predicate is not closed")
        if type(self.count) is not int or self.count <= 0:
            raise ValueError(
                "Auto-Split qualification semantic counts must be positive integers"
            )
        if self.predicate not in _SEMANTIC_PREDICATES_BY_OPERATION[self.operation]:
            raise ValueError(
                "Auto-Split qualification operation and predicate are incompatible"
            )


@dataclass(frozen=True, slots=True)
class AutoSplitQualificationStageTrace:
    """Content-free aggregate outcome for one frozen qualification stage."""

    stage: AutoSplitQualificationStage
    entered_count: int
    survived_count: int
    rejected_count: int
    reason_counts: tuple[tuple[AutoSplitReasonCode, int], ...] = ()
    semantic_failure_counts: tuple[
        AutoSplitQualificationSemanticFailureCount, ...
    ] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.stage, AutoSplitQualificationStage):
            raise ValueError("Auto-Split qualification stage is not closed")
        if any(
            type(count) is not int
            for count in (
                self.entered_count,
                self.survived_count,
                self.rejected_count,
                *(count for _, count in self.reason_counts),
            )
        ):
            raise ValueError("Auto-Split qualification counts must be integers")
        if any(
            not isinstance(reason, AutoSplitReasonCode)
            for reason, _ in self.reason_counts
        ):
            raise ValueError("Auto-Split qualification reasons are not closed")
        if min(
            self.entered_count,
            self.survived_count,
            self.rejected_count,
        ) < 0:
            raise ValueError("Auto-Split qualification counts cannot be negative")
        if self.entered_count != self.survived_count + self.rejected_count:
            raise ValueError(
                "Auto-Split qualification entered count must equal its outcomes"
            )
        if any(count <= 0 for _, count in self.reason_counts):
            raise ValueError(
                "Auto-Split qualification reason counts must be positive"
            )
        reason_values = tuple(reason.value for reason, _ in self.reason_counts)
        if reason_values != tuple(sorted(reason_values)) or len(
            reason_values
        ) != len(set(reason_values)):
            raise ValueError(
                "Auto-Split qualification reasons must be unique and sorted"
            )
        if sum(count for _, count in self.reason_counts) != self.rejected_count:
            raise ValueError(
                "Auto-Split qualification reasons must classify every rejection"
            )
        if any(
            not isinstance(value, AutoSplitQualificationSemanticFailureCount)
            for value in self.semantic_failure_counts
        ):
            raise ValueError(
                "Auto-Split qualification semantic failures are not closed"
            )
        semantic_keys = tuple(
            (value.operation.value, value.predicate.value)
            for value in self.semantic_failure_counts
        )
        if semantic_keys != tuple(sorted(semantic_keys)) or len(
            semantic_keys
        ) != len(set(semantic_keys)):
            raise ValueError(
                "Auto-Split qualification semantic failures must be unique and sorted"
            )
        allowed_operations = _SEMANTIC_OPERATIONS_BY_STAGE.get(self.stage)
        if allowed_operations is None:
            if self.semantic_failure_counts:
                raise ValueError(
                    "Auto-Split non-semantic stages cannot report semantic failures"
                )
            return
        if any(
            value.operation not in allowed_operations
            for value in self.semantic_failure_counts
        ):
            raise ValueError(
                "Auto-Split semantic failure operation does not match its stage"
            )
        if self.rejected_count == 0 and self.semantic_failure_counts:
            raise ValueError(
                "Auto-Split surviving semantic stages cannot report failures"
            )
        if self.rejected_count > 0 and not self.semantic_failure_counts:
            raise ValueError(
                "Auto-Split semantic rejection requires aggregate failures"
            )
        if any(
            value.count > self.rejected_count
            for value in self.semantic_failure_counts
        ):
            raise ValueError(
                "Auto-Split semantic failure count exceeds stage rejections"
            )
        if sum(value.count for value in self.semantic_failure_counts) < (
            self.rejected_count
        ):
            raise ValueError(
                "Auto-Split semantic failures do not cover every rejection"
            )
        if self.stage in {
            AutoSplitQualificationStage.FIRST_CRITIC,
            AutoSplitQualificationStage.CONSENSUS,
        }:
            reason_counts = dict(self.reason_counts)
            semantic_counts = {
                value.predicate: value.count
                for value in self.semantic_failure_counts
            }
            quality_rejections = reason_counts.get(
                AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
                0,
            )
            if semantic_counts.get(
                AutoSplitQualificationSemanticPredicate.EXAMPLE_QUALITY_CONFIRMED,
                0,
            ) != quality_rejections:
                raise ValueError(
                    "Auto-Split critic quality failures do not match its reasons"
                )
            semantic_rejections = reason_counts.get(
                AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                0,
            )
            identity_failures = sum(
                semantic_counts.get(predicate, 0)
                for predicate in (
                    AutoSplitQualificationSemanticPredicate.CONFIRMED,
                    AutoSplitQualificationSemanticPredicate.IDENTITY_ALIGNMENT_CONFIRMED,
                )
            )
            if identity_failures < semantic_rejections:
                raise ValueError(
                    "Auto-Split critic identity failures do not match its reasons"
                )


class AutoSplitGateCode(StrEnum):
    TARGET_BOUNDARY_PASSED = "target_boundary_passed"
    PART_OF_SPEECH_CONSENSUS_PASSED = "part_of_speech_consensus_passed"
    SENTENCE_COMPLETE = "sentence_complete"
    REVIEWER_B_IDENTITY_PASSED = "reviewer_b_identity_passed"
    SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED = (
        "semantic_critic_first_confirmation_passed"
    )
    REVIEWER_A_IDENTITY_PASSED = "reviewer_a_identity_passed"
    METAMORPHIC_POLICY_PASSED = "metamorphic_policy_passed"
    TARGET_ABSENT_CHECK_PASSED = "target_absent_check_passed"
    SEMANTIC_CRITIC_CONSENSUS_PASSED = "semantic_critic_consensus_passed"
    UNIQUE_SIBLING_SENTENCE = "unique_sibling_sentence"


@dataclass(frozen=True, slots=True)
class AutoSplitSenseInput:
    sense_id: str
    part_of_speech: str
    definition: str
    pronunciation: str = ""
    preview_order: int = 0


@dataclass(frozen=True, slots=True)
class AutoSplitRequest:
    term: str
    language_pack_id: str
    card_template_id: str
    senses: tuple[AutoSplitSenseInput, ...]
    primary: str = ""
    secondary: str = ""
    alternate_form_patch: bool = False


@dataclass(frozen=True, slots=True)
class AutoSplitCorpusCandidate:
    sentence: str
    translation: str
    source_id: str
    source_label: str
    source_ref: str
    example_source: str
    example_flag: str
    matched_target: str
    lookup_term: str = ""
    score: float = 0.0


@dataclass(frozen=True, slots=True)
class AutoSplitExampleSuggestion:
    sense_id: str
    sentence: str
    translation: str
    source_id: str
    source_label: str
    source_ref: str
    example_source: str
    example_flag: str
    matched_target: str
    gate_codes: tuple[AutoSplitGateCode, ...]


@dataclass(frozen=True, slots=True)
class AutoSplitReviewCandidate:
    """Structurally safe example that still requires a human semantic choice."""

    sentence: str
    translation: str
    source_id: str
    source_label: str
    source_ref: str
    example_source: str
    example_flag: str
    matched_target: str
    candidate_rank: int
    reason_code: AutoSplitReasonCode


@dataclass(frozen=True, slots=True)
class AutoSplitSenseAbstention:
    sense_id: str
    reason_code: AutoSplitReasonCode
    review_candidates: tuple[AutoSplitReviewCandidate, ...] = ()


@dataclass(frozen=True, slots=True)
class AutoSplitProposal:
    status: AutoSplitProposalStatus
    suggestions: tuple[AutoSplitExampleSuggestion, ...]
    abstentions: tuple[AutoSplitSenseAbstention, ...]
    policy_version: str
    model_name: str
    model_digest: str
    analyzer_identity: str
    analyzer_artifact_sha256: str
    corpus_release_id: str
    cache_hit: bool = False


@dataclass(frozen=True, slots=True)
class AutoSplitLinguisticToken:
    text: str
    part_of_speech: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class AutoSplitLinguisticRole:
    predicate: str
    target: str
    role: str


@dataclass(frozen=True, slots=True)
class AutoSplitLinguisticAnalysis:
    analyzer_identity: str
    tokens: tuple[AutoSplitLinguisticToken, ...]
    roles: tuple[AutoSplitLinguisticRole, ...] = ()


@dataclass(frozen=True, slots=True)
class AutoSplitDeterministicDecision:
    accepted: bool
    matched_target: str = ""
    gate_codes: tuple[AutoSplitGateCode, ...] = ()
    reason_code: AutoSplitReasonCode | None = None


@dataclass(frozen=True, slots=True)
class AutoSplitSentenceQualityDecision:
    accepted: bool
    gate_codes: tuple[AutoSplitGateCode, ...] = ()
    reason_code: AutoSplitReasonCode | None = None


@dataclass(frozen=True, slots=True)
class AutoSplitReviewCase:
    case_id: str
    term: str
    selected_sense_id: str
    senses: tuple[AutoSplitSenseInput, ...]
    candidate: AutoSplitCorpusCandidate
    candidate_rank: int

    def __post_init__(self) -> None:
        if type(self.candidate_rank) is not int or self.candidate_rank < 0:
            raise ValueError("Auto-Split candidate rank must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class AutoSplitReviewerDecision:
    accepted: bool
    selected_sense_id: str
    independent_lexeme: bool
    part_of_speech_match: bool
    complete_clause: bool
    context_independent: bool
    natural_enough: bool
    generalizable: bool
    learner_useful: bool


@dataclass(frozen=True, slots=True)
class AutoSplitCandidateReviewOutcome:
    accepted: bool
    gate_codes: tuple[AutoSplitGateCode, ...] = ()
    reason_code: AutoSplitReasonCode | None = None


@dataclass(frozen=True, slots=True)
class AutoSplitSemanticCriticDecision:
    confirmed: bool
    selected_sense_id: str
    example_quality_confirmed: bool
    identity_alignment_confirmed: bool
