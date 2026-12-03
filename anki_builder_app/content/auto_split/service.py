"""Read-only orchestration for one profile-scoped Auto-Split proposal."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleQuery
from anki_builder_app.content.corpora.example_retrieval import CorpusSourceReport
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker

from .cache import auto_split_cache_key, proposal_is_cacheable
from .config import SenseAutoSplitConfig
from .eligibility import request_eligibility_reason
from .execution import AutoSplitWorkBusyError, AutoSplitWorkDeadlineError
from .hanlp_analyzer import (
    HanLPAutoSplitIdentityMismatchError,
    HanLPAutoSplitUnavailableError,
)
from .models import (
    AUTO_SPLIT_CONTENT_ABSTENTION_REASONS,
    AutoSplitCandidateReviewOutcome,
    AutoSplitCorpusCandidate,
    AutoSplitDeterministicDecision,
    AutoSplitExampleSuggestion,
    AutoSplitGateCode,
    AutoSplitLinguisticAnalysis,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitQualificationStage,
    AutoSplitQualificationStageTrace,
    AutoSplitReasonCode,
    AutoSplitReviewCandidate,
    AutoSplitRequest,
    AutoSplitReviewCase,
    AutoSplitSentenceQualityDecision,
    AutoSplitSenseAbstention,
    AutoSplitSenseInput,
)
from .ollama_reviewer import (
    OllamaAutoSplitIdentityMismatchError,
    OllamaAutoSplitInvalidResponseError,
)
from .policy_release import AutoSplitPolicyRelease
from .ports import (
    AutoSplitCandidateReviewer,
    AutoSplitCorpusLookup,
    AutoSplitCorpusReleaseIdentity,
    AutoSplitDeterministicPolicy,
    AutoSplitLinguisticAnalyzer,
    AutoSplitPolicyEvidenceSink,
    AutoSplitProposalCache,
    AutoSplitQualificationTraceSink,
    AutoSplitWorkCoordinator,
)
from .identity import normalize_sentence
from .ranking import rank_candidates_for_sense
from .sentence_quality import evaluate_sentence_quality, safe_display_translation
from .validation import validate_corpus_example_metadata, validate_proposal


@dataclass(frozen=True, slots=True)
class _ScreenedReviewCandidate:
    review_case: AutoSplitReviewCase
    sentence_key: str
    quality: AutoSplitSentenceQualityDecision
    deterministic: AutoSplitDeterministicDecision


_LOCALLY_PROVEN_GATES = frozenset(
    {
        AutoSplitGateCode.TARGET_BOUNDARY_PASSED,
        AutoSplitGateCode.PART_OF_SPEECH_CONSENSUS_PASSED,
        AutoSplitGateCode.SENTENCE_COMPLETE,
        AutoSplitGateCode.UNIQUE_SIBLING_SENTENCE,
    }
)


def _coverage_first_shortlists(
    senses: tuple[AutoSplitSenseInput, ...],
    eligible_by_sense: dict[str, list[_ScreenedReviewCandidate]],
    *,
    maximum_per_sense: int,
) -> dict[str, list[_ScreenedReviewCandidate]]:
    """Keep each sense's best case, then spend fallback slots on corpus breadth."""

    if maximum_per_sense < 1:
        raise ValueError("Auto-Split review candidate bound must be positive")
    selected_by_sense: dict[str, list[_ScreenedReviewCandidate]] = {}
    selected_sentence_keys: set[str] = set()
    ordered_senses = tuple(sorted(senses, key=lambda value: value.preview_order))
    for sense in ordered_senses:
        candidates = eligible_by_sense.get(sense.sense_id, ())
        if not candidates:
            continue
        primary = candidates[0]
        selected_by_sense[sense.sense_id] = [primary]
        selected_sentence_keys.add(primary.sentence_key)

    for _slot in range(1, maximum_per_sense):
        for sense in ordered_senses:
            candidates = eligible_by_sense.get(sense.sense_id, ())
            selected = selected_by_sense.get(sense.sense_id)
            if not candidates or selected is None:
                continue
            own_sentence_keys = {candidate.sentence_key for candidate in selected}
            fallback = next(
                (
                    candidate
                    for candidate in candidates
                    if candidate.sentence_key not in own_sentence_keys
                    and candidate.sentence_key not in selected_sentence_keys
                ),
                None,
            )
            if fallback is None:
                fallback = next(
                    (
                        candidate
                        for candidate in candidates
                        if candidate.sentence_key not in own_sentence_keys
                    ),
                    None,
                )
            if fallback is None:
                continue
            selected.append(fallback)
            selected_sentence_keys.add(fallback.sentence_key)

    return {
        sense.sense_id: [
            replace(
                candidate,
                review_case=replace(
                    candidate.review_case,
                    case_id=(
                        sense.sense_id
                        if index == 0
                        else f"{sense.sense_id}:candidate:{index + 1}"
                    ),
                    candidate_rank=index,
                ),
            )
            for index, candidate in enumerate(
                selected_by_sense.get(sense.sense_id, ())
            )
        ]
        for sense in ordered_senses
        if sense.sense_id in selected_by_sense
    }


def _review_failure_reason(
    reviews: tuple[AutoSplitCandidateReviewOutcome, ...],
    release: AutoSplitPolicyRelease,
) -> AutoSplitReasonCode | None:
    """Validate every reviewer outcome and return a global operational failure."""

    required_review_gates = set(release.required_gates) - _LOCALLY_PROVEN_GATES
    for review in reviews:
        if type(review.accepted) is not bool:
            raise ValueError("Auto-Split reviewer returned a non-boolean outcome")
        if any(not isinstance(gate, AutoSplitGateCode) for gate in review.gate_codes):
            raise ValueError("Auto-Split reviewer returned an unknown gate")
        if len(review.gate_codes) != len(set(review.gate_codes)):
            raise ValueError("Auto-Split reviewer returned duplicate gates")
        if review.accepted:
            if review.reason_code is not None:
                raise ValueError("accepted Auto-Split review retained a rejection reason")
            if set(review.gate_codes) != required_review_gates:
                raise ValueError("accepted Auto-Split review omitted required gates")
            continue
        if not isinstance(review.reason_code, AutoSplitReasonCode):
            raise ValueError("rejected Auto-Split review omitted its reason")
        if review.reason_code not in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS:
            return review.reason_code
    return None


def _maximum_coverage_assignments(
    senses: tuple[AutoSplitSenseInput, ...],
    screened_by_sense: dict[str, list[_ScreenedReviewCandidate]],
    review_by_case: dict[str, AutoSplitCandidateReviewOutcome],
    *,
    required_sense_ids: frozenset[str] = frozenset(),
    readability_ranks: dict[str, int] | None = None,
) -> dict[str, _ScreenedReviewCandidate]:
    """Choose a stable unique-sentence assignment with maximum sense coverage."""

    ordered_senses = tuple(sorted(senses, key=lambda value: value.preview_order))
    best_score = (-1, 0, 0)
    best_assignment: dict[str, _ScreenedReviewCandidate] = {}

    def visit(
        sense_index: int,
        used_sentences: set[str],
        assignment: dict[str, _ScreenedReviewCandidate],
        rank_total: int,
    ) -> None:
        nonlocal best_score, best_assignment
        if sense_index >= len(ordered_senses):
            if not required_sense_ids.issubset(assignment):
                return
            readability_total = (
                sum(readability_ranks[candidate.sentence_key] for candidate in assignment.values())
                if readability_ranks is not None else 0
            )
            score = (len(assignment), -readability_total, -rank_total)
            if score > best_score:
                best_score = score
                best_assignment = dict(assignment)
            return
        sense = ordered_senses[sense_index]
        for candidate in screened_by_sense.get(sense.sense_id, ()):
            outcome = review_by_case[candidate.review_case.case_id]
            if not outcome.accepted or candidate.sentence_key in used_sentences:
                continue
            assignment[sense.sense_id] = candidate
            used_sentences.add(candidate.sentence_key)
            visit(
                sense_index + 1,
                used_sentences,
                assignment,
                rank_total + candidate.review_case.candidate_rank,
            )
            used_sentences.remove(candidate.sentence_key)
            del assignment[sense.sense_id]
        visit(sense_index + 1, used_sentences, assignment, rank_total)

    visit(0, set(), {}, 0)
    return best_assignment


def _unconfirmed_review_candidate(
    screened: _ScreenedReviewCandidate,
    outcome: AutoSplitCandidateReviewOutcome | None,
) -> AutoSplitReviewCandidate:
    """Project one safe manual fallback without weakening automatic approval."""

    reason = (
        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED
        if outcome is None
        else outcome.reason_code
    )
    if reason not in {
        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
    }:
        raise ValueError("unconfirmed Auto-Split candidate lacks a review reason")
    candidate = screened.review_case.candidate
    return AutoSplitReviewCandidate(
        sentence=candidate.sentence,
        translation=safe_display_translation(candidate.translation),
        source_id=candidate.source_id,
        source_label=candidate.source_label,
        source_ref=candidate.source_ref,
        example_source=candidate.example_source,
        example_flag=candidate.example_flag,
        matched_target=screened.deterministic.matched_target,
        candidate_rank=screened.review_case.candidate_rank,
        reason_code=reason,
    )


class AutoSplitService:
    """Build a recommendation without owning any Anki mutation boundary."""

    def __init__(
        self,
        *,
        config: SenseAutoSplitConfig,
        release: AutoSplitPolicyRelease,
        profile_id: str,
        user_id: int | None,
        entrypoint: str,
        corpus_lookup: AutoSplitCorpusLookup,
        corpus_release_identity: AutoSplitCorpusReleaseIdentity,
        analyzer: AutoSplitLinguisticAnalyzer,
        deterministic_policy: AutoSplitDeterministicPolicy,
        reviewer: AutoSplitCandidateReviewer,
        cache: AutoSplitProposalCache,
        coordinator: AutoSplitWorkCoordinator,
        evidence_sink: AutoSplitPolicyEvidenceSink,
        qualification_trace_sink: AutoSplitQualificationTraceSink,
        example_difficulty: str = "advanced",
        readability_ranker: ChineseReadabilityRanker | None = None,
    ) -> None:
        self.config = config
        self.release = release
        self.profile_id = profile_id
        self.user_id = user_id
        self.entrypoint = entrypoint
        self.corpus_lookup = corpus_lookup
        self.corpus_release_identity = corpus_release_identity
        self.analyzer = analyzer
        self.deterministic_policy = deterministic_policy
        self.reviewer = reviewer
        self.cache = cache
        self.coordinator = coordinator
        self.evidence_sink = evidence_sink
        self.qualification_trace_sink = qualification_trace_sink
        self.example_difficulty = example_difficulty
        self.readability_ranker = readability_ranker

    def propose(
        self,
        request: AutoSplitRequest,
        *,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitProposal:
        started = time.monotonic()
        queue_deadline = started + self.config.queue_timeout_seconds
        local_reason = self._local_reason(request)
        if local_reason is not None:
            return self._finish(request, self._failed(request, local_reason), started)
        try:
            corpus_release_id = self.corpus_release_identity.current_release_id(
                deadline_monotonic=queue_deadline
            )
        except Exception as exc:
            return self._finish(
                request,
                self._failed(request, _corpus_failure_reason(exc)),
                started,
            )
        if corpus_release_id != self.release.corpus_release_id:
            return self._finish(
                request,
                self._failed(request, AutoSplitReasonCode.CORPUS_IDENTITY_MISMATCH),
                started,
            )
        key = auto_split_cache_key(
            request,
            profile_id=self.profile_id,
            release=self.release,
            example_difficulty=self.example_difficulty,
        )
        cached = self.cache.get(key)
        if cached is not None:
            try:
                proposal = validate_proposal(request, cached, self.release)
            except ValueError:
                return self._finish(
                    request,
                    self._failed(
                        request, AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
                    ),
                    started,
                )
            return self._finish(
                request,
                replace(proposal, cache_hit=True),
                started,
            )
        try:
            proposal = self.coordinator.run(
                key,
                lambda execution_deadline: self._propose_uncached(
                    request,
                    preflight_corpus_release_id=corpus_release_id,
                    deadline_monotonic=execution_deadline,
                ),
                requester_key=str(self.user_id or self.profile_id),
                queue_deadline_monotonic=queue_deadline,
                execution_timeout_seconds=self.config.execution_timeout_seconds,
                progress=progress,
            )
        except AutoSplitWorkBusyError:
            proposal = self._failed(request, AutoSplitReasonCode.PROVIDER_BUSY)
        except (AutoSplitWorkDeadlineError, TimeoutError):
            proposal = self._failed(request, AutoSplitReasonCode.DEADLINE_EXCEEDED)
        except HanLPAutoSplitIdentityMismatchError:
            proposal = self._failed(
                request, AutoSplitReasonCode.HANLP_IDENTITY_MISMATCH
            )
        except HanLPAutoSplitUnavailableError:
            proposal = self._failed(request, AutoSplitReasonCode.HANLP_UNAVAILABLE)
        except OllamaAutoSplitIdentityMismatchError:
            proposal = self._failed(
                request, AutoSplitReasonCode.OLLAMA_IDENTITY_MISMATCH
            )
        except OllamaAutoSplitInvalidResponseError:
            proposal = self._failed(
                request, AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
            )
        except ExternalCallError as exc:
            proposal = self._failed(request, _ollama_failure_reason(exc))
        except (RuntimeError, ValueError):
            proposal = self._failed(
                request, AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
            )
        return self._finish(request, proposal, started)

    def _local_reason(self, request: AutoSplitRequest) -> AutoSplitReasonCode | None:
        if not self.config.enabled:
            return AutoSplitReasonCode.NOT_ALLOWED
        if not self.release.attested:
            return AutoSplitReasonCode.POLICY_UNATTESTED
        if not self.config.allows_user(self.user_id):
            return AutoSplitReasonCode.NOT_ALLOWED
        return request_eligibility_reason(request, self.release)

    def _propose_uncached(
        self,
        request: AutoSplitRequest,
        *,
        preflight_corpus_release_id: str,
        deadline_monotonic: float,
    ) -> AutoSplitProposal:
        self.analyzer.prepare(deadline_monotonic=deadline_monotonic)
        if self.analyzer.identity != self.release.hanlp_analyzer_identity:
            raise HanLPAutoSplitIdentityMismatchError(
                "the analyzer identity changed after preflight"
            )
        self.reviewer.verify_model(deadline_monotonic=deadline_monotonic)
        corpus_deadline = min(deadline_monotonic, time.monotonic() + 10.0)
        query = CorpusExampleQuery(
            terms=tuple(
                dict.fromkeys(
                    value
                    for value in (request.term, request.primary, request.secondary)
                    if value.strip()
                )
            ),
            pos="",
            enabled_source_ids=frozenset(self.release.source_ids),
            max_results=None,
            deadline_monotonic=corpus_deadline,
            log_prefix="auto_split",
            log_missing_indexes=True,
            validation_mode="caller_owned",
            max_results_per_source=self.release.max_results_per_source,
        )
        try:
            result = self.corpus_lookup.lookup(query)
        except Exception as exc:
            return self._failed(request, _corpus_failure_reason(exc))
        report_failure = _corpus_report_failure_reason(
            result.source_reports,
            expected_source_ids=self.release.source_ids,
        )
        if report_failure is not None:
            return self._failed(request, report_failure)
        if result.release_id != preflight_corpus_release_id:
            return self._failed(
                request, AutoSplitReasonCode.CORPUS_IDENTITY_MISMATCH
            )
        if result.release_id != self.release.corpus_release_id:
            return self._failed(
                request, AutoSplitReasonCode.CORPUS_IDENTITY_MISMATCH
            )
        candidates_list: list[AutoSplitCorpusCandidate] = []
        for corpus_value in result.candidates:
            candidate = AutoSplitCorpusCandidate(
                sentence=corpus_value.text,
                translation=corpus_value.translation,
                source_id=corpus_value.source_id,
                source_label=corpus_value.source or corpus_value.source_id,
                source_ref=corpus_value.ref,
                matched_target=corpus_value.lookup_term or request.term,
                lookup_term=corpus_value.lookup_term,
                score=corpus_value.score,
                example_source=corpus_value.example_source,
                example_flag=corpus_value.example_flag,
            )
            validate_corpus_example_metadata(
                source_id=candidate.source_id,
                source_label=candidate.source_label,
                source_ref=candidate.source_ref,
                example_source=candidate.example_source,
                example_flag=candidate.example_flag,
                release=self.release,
            )
            candidates_list.append(candidate)
        candidates = tuple(candidates_list)
        suggestions: list[AutoSplitExampleSuggestion] = []
        abstention_by_sense: dict[str, AutoSplitSenseAbstention] = {}
        quality_by_candidate = {
            candidate: evaluate_sentence_quality(candidate) for candidate in candidates
        }
        quality_candidates = tuple(
            candidate
            for candidate in candidates
            if quality_by_candidate[candidate].accepted
        )
        analysis_by_sentence: dict[str, AutoSplitLinguisticAnalysis] = {}
        maximum_review_candidates = self.release.maximum_review_candidates_per_sense
        if maximum_review_candidates < 1:
            raise ValueError("Auto-Split review candidate bound must be positive")
        maximum_manual_review_candidates = (
            self.release.maximum_manual_review_candidates_per_sense
        )
        if maximum_manual_review_candidates < maximum_review_candidates:
            raise ValueError(
                "Auto-Split manual review bound must cover automatic review"
            )
        eligible_by_sense: dict[str, list[_ScreenedReviewCandidate]] = {}
        for sense in sorted(request.senses, key=lambda value: value.preview_order):
            rejected_reason = (
                AutoSplitReasonCode.NO_CORPUS_CANDIDATE
                if not candidates
                else AutoSplitReasonCode.SENTENCE_QUALITY_REJECTED
            )
            screened: list[_ScreenedReviewCandidate] = []
            screened_sentence_keys: set[str] = set()
            for ranked in rank_candidates_for_sense(
                sense,
                quality_candidates,
                source_order=self.release.source_ids,
                definition_affinity_weight=self.release.definition_affinity_weight,
            ):
                candidate = ranked.candidate
                sentence_key = normalize_sentence(candidate.sentence)
                if sentence_key in screened_sentence_keys:
                    continue
                analysis = analysis_by_sentence.get(sentence_key)
                if analysis is None:
                    analysis = self.analyzer.analyze(
                        candidate.sentence,
                        deadline_monotonic=deadline_monotonic,
                    )
                    analysis_by_sentence[sentence_key] = analysis
                deterministic = self.deterministic_policy.screen(
                    sense=sense,
                    candidate=candidate,
                    analysis=analysis,
                )
                if not deterministic.accepted:
                    rejected_reason = (
                        deterministic.reason_code
                        or AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
                    )
                    continue
                alternative_index = len(screened)
                review_case = AutoSplitReviewCase(
                    case_id=f"{sense.sense_id}:eligible:{alternative_index + 1}",
                    term=request.term,
                    selected_sense_id=sense.sense_id,
                    senses=request.senses,
                    candidate=candidate,
                    candidate_rank=alternative_index,
                )
                screened_candidate = _ScreenedReviewCandidate(
                    review_case=review_case,
                    sentence_key=sentence_key,
                    quality=quality_by_candidate[candidate],
                    deterministic=deterministic,
                )
                screened_sentence_keys.add(sentence_key)
                screened.append(screened_candidate)
            if screened:
                eligible_by_sense[sense.sense_id] = screened
            else:
                abstention_by_sense[sense.sense_id] = AutoSplitSenseAbstention(
                    sense.sense_id, rejected_reason
                )
        screened_by_sense = _coverage_first_shortlists(
            request.senses,
            eligible_by_sense,
            maximum_per_sense=maximum_review_candidates,
        )
        manual_screened_by_sense = _coverage_first_shortlists(
            request.senses,
            eligible_by_sense,
            maximum_per_sense=maximum_manual_review_candidates,
        )
        review_cases = [
            candidate.review_case
            for sense in sorted(request.senses, key=lambda value: value.preview_order)
            for candidate in screened_by_sense.get(sense.sense_id, ())
        ]

        self.qualification_trace_sink.record(
            _qualification_trace(
                AutoSplitQualificationStage.CANDIDATE_SCREEN,
                entered_count=len(request.senses),
                survived_count=len(screened_by_sense),
                rejection_reasons=tuple(
                    abstention.reason_code
                    for abstention in abstention_by_sense.values()
                ),
            )
        )

        if review_cases:
            reviews = self.reviewer.review_many(
                tuple(review_cases),
                deadline_monotonic=deadline_monotonic,
            )
            if len(reviews) != len(review_cases):
                raise ValueError("Auto-Split reviewer returned the wrong outcome count")
            reviewed_cases = tuple(review_cases)
        else:
            reviews = ()
            reviewed_cases = ()

        review_by_case = dict(
            zip(
                (review_case.case_id for review_case in reviewed_cases),
                reviews,
                strict=True,
            )
        )
        review_by_sense_sentence = {
            (candidate.review_case.selected_sense_id, candidate.sentence_key): (
                review_by_case[candidate.review_case.case_id]
            )
            for candidates_for_sense in screened_by_sense.values()
            for candidate in candidates_for_sense
        }
        review_failure = _review_failure_reason(reviews, self.release)
        if review_failure is not None:
            return self._failed(request, review_failure)
        assignments = _maximum_coverage_assignments(
            request.senses,
            screened_by_sense,
            review_by_case,
        )
        if self.example_difficulty == "beginner" and assignments:
            if self.readability_ranker is None:
                raise RuntimeError("Chinese beginner ranking is not configured")
            # Never spend an automatic review slot on readability. Both modes
            # review identical cases; ease can only break accepted-assignment ties.
            sentences = list(dict.fromkeys(
                case.candidate.sentence for case in reviewed_cases
                if review_by_case[case.case_id].accepted
            ))
            readability_ranks = {
                normalize_sentence(value.sentence): rank
                for rank, value in enumerate(self.readability_ranker.rank(
                    sentences,
                    target_forms=(request.term, request.primary, request.secondary),
                    deadline_monotonic=deadline_monotonic,
                ))
            }
            assignments = _maximum_coverage_assignments(
                request.senses, screened_by_sense, review_by_case,
                required_sense_ids=frozenset(assignments),
                readability_ranks=readability_ranks,
            )
        assigned_sentence_keys = {
            candidate.sentence_key for candidate in assignments.values()
        }
        fallback_suggestion_count = 0
        for sense in sorted(request.senses, key=lambda value: value.preview_order):
            screened_candidates = screened_by_sense.get(sense.sense_id)
            if not screened_candidates:
                continue
            selected = assignments.get(sense.sense_id)
            if selected is None:
                outcomes = tuple(
                    review_by_case[value.review_case.case_id]
                    for value in screened_candidates
                )
                reason = (
                    AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE
                    if any(outcome.accepted for outcome in outcomes)
                    else AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED
                )
                review_candidates: list[AutoSplitReviewCandidate] = []
                for value in manual_screened_by_sense.get(sense.sense_id, ()):
                    if value.sentence_key in assigned_sentence_keys:
                        continue
                    outcome = review_by_sense_sentence.get(
                        (sense.sense_id, value.sentence_key)
                    )
                    if outcome is not None and outcome.reason_code not in {
                        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                        AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO,
                    }:
                        continue
                    review_candidates.append(
                        _unconfirmed_review_candidate(value, outcome)
                    )
                abstention_by_sense[sense.sense_id] = AutoSplitSenseAbstention(
                    sense.sense_id,
                    reason,
                    tuple(review_candidates),
                )
                continue
            review = review_by_case[selected.review_case.case_id]
            candidate = selected.review_case.candidate
            if selected.review_case.candidate_rank > 0:
                fallback_suggestion_count += 1
            gates = tuple(
                gate
                for gate in self.release.required_gates
                if gate
                in {
                    *selected.quality.gate_codes,
                    *selected.deterministic.gate_codes,
                    *review.gate_codes,
                    AutoSplitGateCode.UNIQUE_SIBLING_SENTENCE,
                }
            )
            suggestions.append(
                AutoSplitExampleSuggestion(
                    sense_id=sense.sense_id,
                    sentence=candidate.sentence,
                    translation=safe_display_translation(candidate.translation),
                    source_id=candidate.source_id,
                    source_label=candidate.source_label,
                    source_ref=candidate.source_ref,
                    example_source=candidate.example_source,
                    example_flag=candidate.example_flag,
                    matched_target=selected.deterministic.matched_target,
                    gate_codes=gates,
                )
            )
        self._record_candidate_coverage(
            request,
            review_case_count=len(review_cases),
            assigned_sense_count=len(assignments),
            fallback_suggestion_count=fallback_suggestion_count,
            exhausted_sense_count=sum(
                abstention.reason_code
                is AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED
                for abstention in abstention_by_sense.values()
            ),
        )
        abstentions = tuple(
            abstention_by_sense[sense.sense_id]
            for sense in sorted(request.senses, key=lambda value: value.preview_order)
            if sense.sense_id in abstention_by_sense
        )
        operational_reasons = tuple(
            abstention.reason_code
            for abstention in abstentions
            if abstention.reason_code not in AUTO_SPLIT_CONTENT_ABSTENTION_REASONS
        )
        if operational_reasons:
            proposal = self._failed(request, operational_reasons[0])
        elif suggestions:
            proposal = self._proposal(
                AutoSplitProposalStatus.READY,
                tuple(suggestions),
                abstentions,
            )
        else:
            proposal = self._proposal(
                AutoSplitProposalStatus.ABSTAINED,
                (),
                abstentions,
            )
        proposal = validate_proposal(request, proposal, self.release)
        if proposal_is_cacheable(proposal):
            key = auto_split_cache_key(
                request,
                profile_id=self.profile_id,
                release=self.release,
                example_difficulty=self.example_difficulty,
            )
            self.cache.put(key, proposal)
        return proposal

    def _record_candidate_coverage(
        self,
        request: AutoSplitRequest,
        *,
        review_case_count: int,
        assigned_sense_count: int,
        fallback_suggestion_count: int,
        exhausted_sense_count: int,
    ) -> None:
        self.evidence_sink.record(
            "auto_split_candidate_coverage",
            (
                ("profile_id", self.profile_id),
                ("language_pack_id", request.language_pack_id),
                ("card_template_id", request.card_template_id),
                ("user_id", self.user_id or 0),
                ("entrypoint", self.entrypoint),
                ("review_case_count", review_case_count),
                ("assigned_sense_count", assigned_sense_count),
                ("fallback_suggestion_count", fallback_suggestion_count),
                ("exhausted_sense_count", exhausted_sense_count),
                ("policy_version", self.release.policy_version),
            ),
        )

    def _failed(
        self,
        request: AutoSplitRequest,
        reason: AutoSplitReasonCode,
    ) -> AutoSplitProposal:
        return self._proposal(
            AutoSplitProposalStatus.FAILED,
            (),
            tuple(
                AutoSplitSenseAbstention(sense.sense_id, reason)
                for sense in request.senses
            ),
        )

    def _proposal(
        self,
        status: AutoSplitProposalStatus,
        suggestions: tuple[AutoSplitExampleSuggestion, ...],
        abstentions: tuple[AutoSplitSenseAbstention, ...],
    ) -> AutoSplitProposal:
        return AutoSplitProposal(
            status,
            suggestions,
            abstentions,
            self.release.policy_version,
            self.release.model_name,
            self.release.model_digest,
            self.release.hanlp_analyzer_identity,
            self.release.hanlp_artifact_sha256,
            self.release.corpus_release_id,
        )

    def _finish(
        self,
        request: AutoSplitRequest,
        proposal: AutoSplitProposal,
        started: float,
    ) -> AutoSplitProposal:
        self.qualification_trace_sink.record(
            _qualification_trace(
                AutoSplitQualificationStage.PROPOSAL,
                entered_count=len(request.senses),
                survived_count=len(proposal.suggestions),
                rejection_reasons=tuple(
                    abstention.reason_code for abstention in proposal.abstentions
                ),
            )
        )
        reasons = sorted({value.reason_code.value for value in proposal.abstentions})
        self.evidence_sink.record(
            "auto_split_proposal",
            (
                ("profile_id", self.profile_id),
                ("language_pack_id", request.language_pack_id),
                ("card_template_id", request.card_template_id),
                ("user_id", self.user_id or 0),
                ("entrypoint", self.entrypoint),
                ("status", proposal.status.value),
                ("reason", ",".join(reasons)),
                ("suggestion_count", len(proposal.suggestions)),
                ("abstention_count", len(proposal.abstentions)),
                ("elapsed_ms", int((time.monotonic() - started) * 1_000)),
                ("cache_hit", proposal.cache_hit),
                ("policy_version", self.release.policy_version),
                ("model_digest", self.release.model_digest),
                ("corpus_release_id", self.release.corpus_release_id),
            ),
        )
        return proposal


def _qualification_trace(
    stage: AutoSplitQualificationStage,
    *,
    entered_count: int,
    survived_count: int,
    rejection_reasons: tuple[AutoSplitReasonCode, ...],
) -> AutoSplitQualificationStageTrace:
    reason_counts = tuple(
        (reason, rejection_reasons.count(reason))
        for reason in sorted(set(rejection_reasons), key=lambda value: value.value)
    )
    return AutoSplitQualificationStageTrace(
        stage,
        entered_count,
        survived_count,
        len(rejection_reasons),
        reason_counts,
    )


def _corpus_failure_reason(exc: BaseException) -> AutoSplitReasonCode:
    if isinstance(exc, TimeoutError):
        return AutoSplitReasonCode.DEADLINE_EXCEEDED
    if isinstance(exc, ExternalCallError) and exc.kind in {
        ExternalCallFailureKind.CANCELLED,
        ExternalCallFailureKind.TIMEOUT,
    }:
        return AutoSplitReasonCode.DEADLINE_EXCEEDED
    return AutoSplitReasonCode.CORPUS_UNAVAILABLE


def _corpus_report_failure_reason(
    reports: tuple[CorpusSourceReport, ...],
    *,
    expected_source_ids: tuple[str, ...],
) -> AutoSplitReasonCode | None:
    observed_source_ids = tuple(report.source_id for report in reports)
    if len(observed_source_ids) != len(set(observed_source_ids)) or set(
        observed_source_ids
    ) != set(expected_source_ids):
        return AutoSplitReasonCode.CORPUS_UNAVAILABLE
    timed_out = any(
        report.timed_out
        or report.status == "timeout"
        or report.failure_kind in {"cancelled", "timeout"}
        for report in reports
    )
    if timed_out:
        return AutoSplitReasonCode.DEADLINE_EXCEEDED
    if any(
        report.status not in {"hit", "miss"}
        or report.missing
        or report.skipped
        or bool(report.error)
        or bool(report.failure_kind)
        for report in reports
    ):
        return AutoSplitReasonCode.CORPUS_UNAVAILABLE
    return None


def _ollama_failure_reason(exc: ExternalCallError) -> AutoSplitReasonCode:
    if exc.kind in {
        ExternalCallFailureKind.CANCELLED,
        ExternalCallFailureKind.TIMEOUT,
    }:
        return AutoSplitReasonCode.DEADLINE_EXCEEDED
    if exc.kind is ExternalCallFailureKind.INVALID_RESPONSE:
        return AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE
    return AutoSplitReasonCode.OLLAMA_UNAVAILABLE
