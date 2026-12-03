"""Fail-closed structural validation for fresh and cached proposals."""

from __future__ import annotations

import re

from anki_builder_app.content.examples.metadata import (
    EXAMPLE_SOURCE_CORPUS,
    anki_example_field_metadata,
)

from .identity import has_control_or_surrogate, normalize_sentence
from .models import (
    AUTO_SPLIT_CONTENT_ABSTENTION_REASONS,
    AutoSplitGateCode,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitReasonCode,
    AutoSplitReviewCandidate,
    AutoSplitRequest,
)
from .policy_release import AutoSplitPolicyRelease


_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
_REVIEW_CANDIDATE_REASONS = frozenset(
    {
        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
    }
)


def validate_corpus_example_metadata(
    *,
    source_id: str,
    source_label: str,
    source_ref: str,
    example_source: str,
    example_flag: str,
    release: AutoSplitPolicyRelease,
) -> None:
    """Require one release-owned corpus source and its canonical Anki metadata."""

    _validate_display_field(source_id, "source identity", 200)
    _validate_display_field(source_label, "source label", 200)
    _validate_display_field(source_ref, "source reference", 1_000)
    _validate_display_field(example_source, "example source", 200)
    _validate_display_field(example_flag, "example flag", 200)
    if source_id not in release.source_ids:
        raise ValueError("proposal source identity is outside the policy release")
    expected_source, expected_flag = anki_example_field_metadata(
        source=source_label,
        flag=source_label,
    )
    if expected_source != EXAMPLE_SOURCE_CORPUS:
        raise ValueError("proposal source label is not canonical corpus provenance")
    if (example_source, example_flag) != (expected_source, expected_flag):
        raise ValueError("proposal corpus metadata is not canonical")


def validate_proposal(
    request: AutoSplitRequest,
    proposal: AutoSplitProposal,
    release: AutoSplitPolicyRelease,
) -> AutoSplitProposal:
    """Validate every identity, sense, field, and gate before use."""

    if not isinstance(proposal.status, AutoSplitProposalStatus):
        raise ValueError("proposal status is not part of the closed contract")
    if type(proposal.cache_hit) is not bool:
        raise ValueError("proposal cache marker must be a boolean")
    _validate_identities(proposal, release)
    requested_ids = {sense.sense_id for sense in request.senses}
    suggestion_ids = [suggestion.sense_id for suggestion in proposal.suggestions]
    abstention_ids = [abstention.sense_id for abstention in proposal.abstentions]
    accounted_ids = set((*suggestion_ids, *abstention_ids))
    if accounted_ids != requested_ids:
        raise ValueError("proposal must account for every requested sense exactly once")
    if len(suggestion_ids) != len(set(suggestion_ids)):
        raise ValueError("proposal contains duplicate suggestion sense identities")
    if len(abstention_ids) != len(set(abstention_ids)):
        raise ValueError("proposal contains duplicate abstention sense identities")
    if set(suggestion_ids) & set(abstention_ids):
        raise ValueError("proposal suggests and abstains from the same sense")
    if proposal.status is AutoSplitProposalStatus.READY:
        if not proposal.suggestions:
            raise ValueError("ready proposals require at least one suggestion")
        if any(
            abstention.reason_code not in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS
            for abstention in proposal.abstentions
        ):
            raise ValueError("ready proposals may contain only content abstentions")
    elif proposal.suggestions:
        raise ValueError("non-ready proposals cannot contain suggestions")
    if proposal.status is AutoSplitProposalStatus.ABSTAINED and any(
        abstention.reason_code not in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS
        for abstention in proposal.abstentions
    ):
        raise ValueError("abstained proposals require per-sense content reasons")
    if proposal.status is AutoSplitProposalStatus.FAILED:
        failure_reasons = {
            abstention.reason_code for abstention in proposal.abstentions
        }
        if (
            len(failure_reasons) != 1
            or next(iter(failure_reasons))
            in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS
        ):
            raise ValueError("failed proposals require one global operational reason")
    required_gates = set(release.required_gates)
    sentences: set[str] = set()
    for suggestion in proposal.suggestions:
        _validate_display_field(suggestion.sentence, "sentence", 500)
        _validate_optional_display_field(
            suggestion.translation, "translation", 1_000
        )
        validate_corpus_example_metadata(
            source_id=suggestion.source_id,
            source_label=suggestion.source_label,
            source_ref=suggestion.source_ref,
            example_source=suggestion.example_source,
            example_flag=suggestion.example_flag,
            release=release,
        )
        _validate_display_field(suggestion.matched_target, "matched target", 128)
        if any(
            not isinstance(gate_code, AutoSplitGateCode)
            for gate_code in suggestion.gate_codes
        ):
            raise ValueError("suggestion contains an unknown policy gate")
        if set(suggestion.gate_codes) != required_gates:
            raise ValueError("suggestion gates do not exactly match the policy release")
        if len(suggestion.gate_codes) != len(required_gates):
            raise ValueError("suggestion gates must be unique")
        sentence_key = normalize_sentence(suggestion.sentence)
        if sentence_key in sentences:
            raise ValueError("proposal reuses a sibling sentence")
        sentences.add(sentence_key)
    for abstention in proposal.abstentions:
        if not isinstance(abstention.reason_code, AutoSplitReasonCode):
            raise ValueError("proposal contains an unknown abstention reason")
        if len(abstention.review_candidates) > (
            release.maximum_manual_review_candidates_per_sense
        ):
            raise ValueError("proposal contains too many manual review candidates")
        if abstention.review_candidates and abstention.reason_code not in {
            AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED,
            AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE,
        }:
            raise ValueError("review candidates require an exhausted sense")
        ranks: set[int] = set()
        abstention_sentences: set[str] = set()
        for candidate in abstention.review_candidates:
            _validate_review_candidate(
                candidate,
                maximum_rank=release.maximum_manual_review_candidates_per_sense,
                release=release,
            )
            if candidate.candidate_rank in ranks:
                raise ValueError("review candidates contain a duplicate rank")
            ranks.add(candidate.candidate_rank)
            sentence_key = normalize_sentence(candidate.sentence)
            if sentence_key in abstention_sentences or sentence_key in sentences:
                raise ValueError("review candidates reuse a proposal sentence")
            abstention_sentences.add(sentence_key)
    return proposal


def _validate_review_candidate(
    candidate: AutoSplitReviewCandidate,
    *,
    maximum_rank: int,
    release: AutoSplitPolicyRelease,
) -> None:
    _validate_display_field(candidate.sentence, "review candidate sentence", 500)
    _validate_optional_display_field(
        candidate.translation, "review candidate translation", 1_000
    )
    validate_corpus_example_metadata(
        source_id=candidate.source_id,
        source_label=candidate.source_label,
        source_ref=candidate.source_ref,
        example_source=candidate.example_source,
        example_flag=candidate.example_flag,
        release=release,
    )
    _validate_display_field(candidate.matched_target, "review candidate target", 128)
    if (
        type(candidate.candidate_rank) is not int
        or not 0 <= candidate.candidate_rank < maximum_rank
    ):
        raise ValueError("review candidate rank is outside the manual review bound")
    if candidate.reason_code not in _REVIEW_CANDIDATE_REASONS:
        raise ValueError("review candidate requires a closed review reason")


def _validate_identities(
    proposal: AutoSplitProposal,
    release: AutoSplitPolicyRelease,
) -> None:
    expected = (
        (proposal.policy_version, release.policy_version, "policy"),
        (proposal.model_name, release.model_name, "model name"),
        (proposal.model_digest, release.model_digest, "model digest"),
        (
            proposal.analyzer_identity,
            release.hanlp_analyzer_identity,
            "analyzer",
        ),
        (
            proposal.analyzer_artifact_sha256,
            release.hanlp_artifact_sha256,
            "analyzer artifact",
        ),
        (proposal.corpus_release_id, release.corpus_release_id, "corpus release"),
    )
    for actual, wanted, label in expected:
        if actual != wanted:
            raise ValueError(f"proposal {label} identity does not match the policy release")
    for value, label in (
        (proposal.model_digest, "model digest"),
        (proposal.analyzer_artifact_sha256, "analyzer artifact"),
        (proposal.corpus_release_id, "corpus release"),
    ):
        if _SHA256_PATTERN.fullmatch(value) is None:
            raise ValueError(f"proposal {label} must be a lowercase SHA-256 digest")


def _validate_display_field(value: str, label: str, maximum: int) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or has_control_or_surrogate(value)
    ):
        raise ValueError(f"proposal {label} violates the structured-output bounds")


def _validate_optional_display_field(
    value: str,
    label: str,
    maximum: int,
) -> None:
    if not value:
        return
    _validate_display_field(value, label, maximum)
