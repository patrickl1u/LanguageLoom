from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from anki_builder_app.content.auto_split.cache import auto_split_cache_key
from anki_builder_app.content.auto_split.config import (
    AutoSplitExposureMode,
    SenseAutoSplitConfig,
)
from anki_builder_app.content.auto_split.execution import (
    BoundedAutoSplitWorkCoordinator,
)
from anki_builder_app.content.auto_split.identity import sense_identity
from anki_builder_app.content.auto_split.models import (
    AutoSplitCandidateReviewOutcome,
    AutoSplitDeterministicDecision,
    AutoSplitExampleSuggestion,
    AutoSplitGateCode,
    AutoSplitLinguisticAnalysis,
    AutoSplitLinguisticToken,
    AutoSplitProposal,
    AutoSplitProposalStatus,
    AutoSplitQualificationStage,
    AutoSplitQualificationStageTrace,
    AutoSplitReasonCode,
    AutoSplitRequest,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.content.auto_split.service import AutoSplitService
from anki_builder_app.content.auto_split.validation import validate_proposal
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusSourceReport,
)
from anki_builder_app.content.examples.readability import ChineseReadabilityRanker
from anki_builder_app.deck_content.positioning import FrequencyLookupResult


def _release():
    return replace(
        INITIAL_AUTO_SPLIT_POLICY_RELEASE,
        attested=True,
        hanlp_analyzer_identity="hanlp-test",
        hanlp_artifact_sha256="a" * 64,
        corpus_release_id="b" * 64,
    )


def _request() -> AutoSplitRequest:
    senses = tuple(
        AutoSplitSenseInput(
            sense_identity(
                term="\u8a5e",
                part_of_speech="noun",
                definition=definition,
                pronunciation="ci",
            ),
            "noun",
            definition,
            "ci",
            index,
        )
        for index, definition in enumerate(("first meaning", "second meaning"))
    )
    return AutoSplitRequest("\u8a5e", "chinese", "template", senses)


def _three_sense_request() -> AutoSplitRequest:
    senses = tuple(
        AutoSplitSenseInput(
            sense_identity(
                term="\u8a5e",
                part_of_speech="noun",
                definition=definition,
                pronunciation="ci",
            ),
            "noun",
            definition,
            "ci",
            index,
        )
        for index, definition in enumerate(
            ("first meaning", "second meaning", "third meaning")
        )
    )
    return AutoSplitRequest("\u8a5e", "chinese", "template", senses)


class _Corpus:
    def __init__(self, release_id: str) -> None:
        self.release_id = release_id
        self.result_release_id = release_id
        self.preflights = 0
        self.queries = []
        self.source_reports = tuple(
            CorpusSourceReport(
                source_id,
                "parallel",
                "sync",
                "hit",
                1,
                accepted_candidates=1,
            )
            for source_id in INITIAL_AUTO_SPLIT_POLICY_RELEASE.source_ids
        )
        self.candidates = (
            CorpusExampleCandidate(
                "\u8a5e\u662f\u7b2c\u4e00\u500b\u610f\u601d\u3002",
                "first meaning.",
                "General",
                "general",
                "\u8a5e",
                "corpus",
                "General",
                "parallel",
                "sync",
                ref="first",
            ),
            CorpusExampleCandidate(
                "\u8a5e\u4e5f\u6709\u7b2c\u4e8c\u500b\u610f\u601d\u3002",
                "second meaning.",
                "General",
                "general",
                "\u8a5e",
                "corpus",
                "General",
                "parallel",
                "sync",
                ref="second",
            ),
        )

    def current_release_id(self, *, deadline_monotonic: float) -> str:
        del deadline_monotonic
        self.preflights += 1
        return self.release_id

    def lookup(self, query):
        self.queries.append(query)
        return CorpusExampleLookupResult(
            self.candidates,
            self.source_reports,
            self.result_release_id,
        )


class _FailingLookup:
    def lookup(self, query):
        del query
        raise RuntimeError("corpus unavailable")


class _Analyzer:
    identity = "hanlp-test"

    def __init__(self) -> None:
        self.prepares = 0
        self.analyses = 0

    def prepare(self, *, deadline_monotonic: float) -> None:
        del deadline_monotonic
        self.prepares += 1

    def analyze(
        self, sentence: str, *, deadline_monotonic: float
    ) -> AutoSplitLinguisticAnalysis:
        del deadline_monotonic
        self.analyses += 1
        offset = sentence.index("\u8a5e")
        return AutoSplitLinguisticAnalysis(
            self.identity,
            (AutoSplitLinguisticToken("\u8a5e", "NN", offset, offset + 1),),
        )


class _Deterministic:
    def screen(self, *, sense, candidate, analysis):
        del sense, analysis
        return AutoSplitDeterministicDecision(
            True,
            candidate.matched_target,
            (
                AutoSplitGateCode.TARGET_BOUNDARY_PASSED,
                AutoSplitGateCode.PART_OF_SPEECH_CONSENSUS_PASSED,
            ),
        )


class _RejectFirstDeterministic(_Deterministic):
    def screen(self, *, sense, candidate, analysis):
        if candidate.source_ref == "deterministic-reject":
            return AutoSplitDeterministicDecision(
                False,
                reason_code=AutoSplitReasonCode.BOUNDARY_REJECTED,
            )
        return super().screen(sense=sense, candidate=candidate, analysis=analysis)


class _SeparateSenses(_Deterministic):
    def screen(self, *, sense, candidate, analysis):
        if (sense.preview_order == 1) != (candidate.source_ref == "second"):
            return AutoSplitDeterministicDecision(
                False, reason_code=AutoSplitReasonCode.BOUNDARY_REJECTED
            )
        return super().screen(sense=sense, candidate=candidate, analysis=analysis)


class _Reviewer:
    def __init__(self) -> None:
        self.verifications = 0
        self.reviews = 0
        self.review_cases = ()

    def verify_model(self, *, deadline_monotonic: float) -> None:
        del deadline_monotonic
        self.verifications += 1

    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(_accepted_review_outcome() for _ in review_cases)


class _RejectFirstReviewer(_Reviewer):
    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(
            AutoSplitCandidateReviewOutcome(
                False,
                reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
            )
            if review_case.candidate_rank == 0
            else _accepted_review_outcome()
            for review_case in review_cases
        )


class _RejectAllReviewer(_Reviewer):
    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(
            AutoSplitCandidateReviewOutcome(
                False,
                reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
            )
            for _review_case in review_cases
        )


class _SenseSpecificFallbackReviewer(_Reviewer):
    def __init__(self, expected_ref_by_sense_id: dict[str, str]) -> None:
        super().__init__()
        self.expected_ref_by_sense_id = expected_ref_by_sense_id

    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(
            _accepted_review_outcome()
            if review_case.candidate.source_ref
            == self.expected_ref_by_sense_id[review_case.selected_sense_id]
            else AutoSplitCandidateReviewOutcome(
                False,
                reason_code=AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
            )
            for review_case in review_cases
        )


class _OperationalFirstReviewer(_Reviewer):
    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(
            AutoSplitCandidateReviewOutcome(
                False,
                reason_code=AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE,
            )
            if review_case.candidate_rank == 0
            else _accepted_review_outcome()
            for review_case in review_cases
        )


class _MissingReasonReviewer(_Reviewer):
    def review_many(
        self, review_cases, *, deadline_monotonic: float
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]:
        del deadline_monotonic
        self.reviews += 1
        self.review_cases = tuple(review_cases)
        return tuple(
            AutoSplitCandidateReviewOutcome(False)
            for _review_case in review_cases
        )


def _accepted_review_outcome() -> AutoSplitCandidateReviewOutcome:
    return AutoSplitCandidateReviewOutcome(
        True,
        (
            AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,
            AutoSplitGateCode.SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED,
            AutoSplitGateCode.REVIEWER_A_IDENTITY_PASSED,
            AutoSplitGateCode.METAMORPHIC_POLICY_PASSED,
            AutoSplitGateCode.TARGET_ABSENT_CHECK_PASSED,
            AutoSplitGateCode.SEMANTIC_CRITIC_CONSENSUS_PASSED,
        ),
    )


class _Cache:
    def __init__(self) -> None:
        self.values: dict[str, AutoSplitProposal] = {}

    def get(self, key: str) -> AutoSplitProposal | None:
        return self.values.get(key)

    def put(self, key: str, proposal: AutoSplitProposal) -> None:
        self.values[key] = proposal


class _Evidence:
    def __init__(self) -> None:
        self.events = []

    def record(self, event: str, fields) -> None:
        self.events.append((event, dict(fields)))


class _QualificationTrace:
    def __init__(self) -> None:
        self.traces: list[AutoSplitQualificationStageTrace] = []

    def record(self, trace: AutoSplitQualificationStageTrace) -> None:
        self.traces.append(trace)


def _service(*, enabled: bool = True, attested: bool = True):
    release = replace(_release(), attested=attested)
    corpus = _Corpus(release.corpus_release_id)
    analyzer = _Analyzer()
    reviewer = _Reviewer()
    cache = _Cache()
    evidence = _Evidence()
    qualification_trace = _QualificationTrace()
    service = AutoSplitService(
        config=SenseAutoSplitConfig(
            enabled,
            frozenset({42}),
            "http://ollama",
            Path("/verified/hanlp"),
            exposure_mode=(
                AutoSplitExposureMode.ALLOWLIST
                if enabled
                else AutoSplitExposureMode.DISABLED
            ),
        ),
        release=release,
        profile_id="profile",
        user_id=42,
        entrypoint="addcards",
        corpus_lookup=corpus,
        corpus_release_identity=corpus,
        analyzer=analyzer,
        deterministic_policy=_Deterministic(),
        reviewer=reviewer,
        cache=cache,
        coordinator=BoundedAutoSplitWorkCoordinator(max_pending=2),
        evidence_sink=evidence,
        qualification_trace_sink=qualification_trace,
    )
    return service, release, corpus, analyzer, reviewer, cache, evidence


class AutoSplitServiceTests(unittest.TestCase):
    def test_all_authorized_users_reach_review_without_allowlist_membership(self) -> None:
        from tests.helpers.selective_add_views import selective_preview
        from anki_builder_app.study_profiles.models import StudyProfile
        from anki_builder_app.deck_content.workflows.auto_split_review import (
            AutoSplitExposurePolicy, AutoSplitReviewWorkflow, AutoSplitReviewEntryPoint,
        )
        template = selective_preview()
        request = _request()
        preview = replace(
            template, term=request.term, primary=request.term, language_pack_id="chinese",
            card_template_id=request.card_template_id, profile_id="profile",
            options=tuple(replace(
                template.options[0], option_id=f"sense-{index}", sense_index=index + 1,
                pos_label=sense.part_of_speech, definition=sense.definition,
                pronunciation=sense.pronunciation, pronunciation_options=(),
            ) for index, sense in enumerate(request.senses)),
        )
        for user_id in (42, 99):
            with self.subTest(user_id=user_id):
                service, release, corpus, _, _, _, evidence = _service()
                service.config = replace(
                    service.config,
                    exposure_mode=AutoSplitExposureMode.ALL_AUTHORIZED,
                    allowed_user_ids=frozenset(),
                )
                service.user_id = user_id
                service.profile_id = f"profile-{user_id}"
                profile = StudyProfile(service.profile_id, "Chinese", "runtime", "Deck", "Model", card_template_id=request.card_template_id, owner_user_id=user_id)
                workflow = AutoSplitReviewWorkflow(
                    profile, AutoSplitExposurePolicy(service.config, release), service, release, evidence,
                )
                result = workflow.propose(replace(preview, profile_id=service.profile_id), user_id=user_id, entrypoint=AutoSplitReviewEntryPoint.ADD_CARD)
                self.assertTrue(result.ready)
                self.assertTrue(corpus.queries)
                self.assertEqual(len(result.selection.selected_examples), 2)

    def test_audience_denials_do_not_access_runtime_or_cache(self) -> None:
        for mode, user_id in (
            (AutoSplitExposureMode.ALL_AUTHORIZED, None),
            (AutoSplitExposureMode.ALLOWLIST, None),
            (AutoSplitExposureMode.ALLOWLIST, 99),
        ):
            with self.subTest(mode=mode, user_id=user_id):
                service, _, corpus, analyzer, reviewer, cache, _ = _service()
                service.config = replace(
                    service.config, exposure_mode=mode,
                    allowed_user_ids=(frozenset({42}) if mode is AutoSplitExposureMode.ALLOWLIST else frozenset()),
                )
                service.user_id = user_id
                proposal = service.propose(_request())
                self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
                self.assertEqual({a.reason_code for a in proposal.abstentions}, {AutoSplitReasonCode.NOT_ALLOWED})
                self.assertEqual(corpus.preflights, 0)
                self.assertEqual(analyzer.prepares, 0)
                self.assertEqual(reviewer.verifications, 0)
                self.assertEqual(cache.values, {})

    def test_beginner_prefers_a_shorter_same_sense_candidate_without_losing_coverage(self) -> None:
        class _Frequencies:
            def frequencies(self, terms, *, deadline_monotonic):
                return FrequencyLookupResult({term: 1 for term in terms})

        advanced, _, advanced_corpus, _, advanced_reviewer, _, _ = _service()
        beginner, _, beginner_corpus, _, beginner_reviewer, _, _ = _service()
        shorter = CorpusExampleCandidate(
            "這個詞可以表示第一種常見意思。", "first meaning.",
            "General", "general", "詞", "corpus", "General", "parallel", "sync",
            ref="shorter",
        )
        candidates = (
            replace(advanced_corpus.candidates[0],
                    text="這個詞可以用來說明在非常複雜的情況之下仍然需要仔細討論的第一種意思。", score=100),
            replace(shorter, score=99),
            advanced_corpus.candidates[1],
        )
        advanced_corpus.candidates = beginner_corpus.candidates = candidates
        advanced.deterministic_policy = beginner.deterministic_policy = _SeparateSenses()
        advanced_frequencies = Mock()
        advanced.readability_ranker = ChineseReadabilityRanker(advanced_frequencies)
        beginner.example_difficulty = "beginner"
        beginner.readability_ranker = ChineseReadabilityRanker(_Frequencies())

        advanced_result = advanced.propose(_request())
        beginner_result = beginner.propose(_request())

        self.assertEqual(len(advanced_result.suggestions), 2)
        self.assertEqual(len(beginner_result.suggestions), 2)
        self.assertNotEqual(
            advanced_result.suggestions[0].sentence,
            beginner_result.suggestions[0].sentence,
        )
        self.assertEqual(beginner_result.suggestions[0].sentence, shorter.text)
        self.assertEqual(advanced_result.suggestions[0].source_ref, "first")
        self.assertEqual(advanced_reviewer.review_cases, beginner_reviewer.review_cases)
        self.assertEqual(len(beginner_reviewer.review_cases), 3)
        advanced_frequencies.frequencies.assert_not_called()

    def test_beginner_does_not_displace_semantically_valid_fallback(self) -> None:
        proposals, reviewed = [], []
        for difficulty in ("advanced", "beginner"):
            service, _, corpus, _, _, _, _ = _service()
            template = corpus.candidates[0]
            corpus.candidates = (
                replace(template, text="這個詞可以用來說明在非常複雜的情況之下仍然需要仔細討論的第一種意思。", score=100, ref="wrong"),
                replace(template, text="遇到不同情況的時候我們可以用這個詞來表達這裏討論的第一種具體意思。", score=99, ref="correct"),
                replace(template, text="這個詞可以表示第一種意思。", score=98, ref="easier-wrong"),
                corpus.candidates[1],
            )
            service.deterministic_policy = _SeparateSenses()
            service.reviewer = _SenseSpecificFallbackReviewer({
                _request().senses[0].sense_id: "correct",
                _request().senses[1].sense_id: "second",
            })
            service.example_difficulty = difficulty
            frequencies = Mock()
            frequencies.frequencies.return_value = FrequencyLookupResult({})
            service.readability_ranker = ChineseReadabilityRanker(frequencies)
            proposals.append(service.propose(_request()))
            reviewed.append(service.reviewer.review_cases)
        self.assertEqual(reviewed[0], reviewed[1])
        self.assertEqual(proposals[0], proposals[1])
        self.assertEqual({s.source_ref for s in proposals[1].suggestions}, {"correct", "second"})

    def test_beginner_preserves_baseline_senses_with_shared_untranslated_candidates(self) -> None:
        proposals, reviewed = [], []
        for difficulty in ("advanced", "beginner"):
            service, _, corpus, _, reviewer, _, _ = _service()
            corpus.candidates = tuple(replace(c, translation="") for c in corpus.candidates)
            service.example_difficulty = difficulty
            frequencies = Mock()
            frequencies.frequencies.return_value = FrequencyLookupResult({})
            service.readability_ranker = ChineseReadabilityRanker(frequencies)
            proposals.append(service.propose(_three_sense_request()))
            reviewed.append(reviewer.review_cases)
        self.assertEqual(reviewed[0], reviewed[1])
        self.assertEqual(
            {s.sense_id for s in proposals[0].suggestions},
            {s.sense_id for s in proposals[1].suggestions},
        )
        self.assertEqual(len(proposals[1].suggestions), 2)
        self.assertEqual(len({s.sentence for s in proposals[1].suggestions}), 2)
        self.assertTrue(all(s.translation == "" for s in proposals[1].suggestions))

    def test_beginner_rejects_all_vetoed_candidates_without_readability_work(self) -> None:
        service, _, _, _, _, _, _ = _service()
        service.reviewer = _RejectAllReviewer()
        service.example_difficulty = "beginner"
        frequencies = Mock()
        service.readability_ranker = ChineseReadabilityRanker(frequencies)
        result = service.propose(_request())
        self.assertEqual(result.suggestions, ())
        self.assertEqual(len(result.abstentions), 2)
        self.assertTrue(all(a.reason_code == AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED for a in result.abstentions))
        frequencies.frequencies.assert_not_called()

    def test_beginner_does_not_extend_expired_model_review_budget(self) -> None:
        clock = [100.0]

        class DeadlineReviewer(_Reviewer):
            def review_many(self, review_cases, *, deadline_monotonic):
                outcomes = super().review_many(review_cases, deadline_monotonic=deadline_monotonic)
                clock[0] = deadline_monotonic
                return outcomes

        service, _, _, _, _, _, _ = _service()
        service.reviewer = DeadlineReviewer()
        service.example_difficulty = "beginner"
        frequencies = Mock()
        service.readability_ranker = ChineseReadabilityRanker(frequencies)
        with patch("time.monotonic", side_effect=lambda: clock[0]):
            proposal = service.propose(_request())
        self.assertEqual(len(proposal.suggestions), 2)
        frequencies.frequencies.assert_not_called()

    def test_disabled_or_unattested_returns_before_any_runtime_access(self) -> None:
        for enabled, attested, reason in (
            (False, True, AutoSplitReasonCode.NOT_ALLOWED),
            (True, False, AutoSplitReasonCode.POLICY_UNATTESTED),
        ):
            with self.subTest(reason=reason):
                service, _, corpus, analyzer, reviewer, cache, _ = _service(
                    enabled=enabled, attested=attested
                )
                proposal = service.propose(_request())
                self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
                self.assertEqual(
                    {value.reason_code for value in proposal.abstentions}, {reason}
                )
                self.assertIs(
                    validate_proposal(_request(), proposal, service.release), proposal
                )
                self.assertEqual(corpus.preflights, 0)
                self.assertEqual(corpus.queries, [])
                self.assertEqual(analyzer.prepares, 0)
                self.assertEqual(reviewer.verifications, 0)
                self.assertEqual(cache.values, {})
                self.assertEqual(
                    service.qualification_trace_sink.traces,
                    [
                        AutoSplitQualificationStageTrace(
                            AutoSplitQualificationStage.PROPOSAL,
                            2,
                            0,
                            2,
                            ((reason, 2),),
                        )
                    ],
                )

    def test_one_miss_uses_one_five_source_batch_and_caches_ready_result(self) -> None:
        service, release, corpus, analyzer, reviewer, cache, evidence = _service()

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertEqual(len(proposal.suggestions), 2)
        self.assertEqual(
            {
                (
                    suggestion.source_id,
                    suggestion.source_label,
                    suggestion.source_ref,
                    suggestion.example_source,
                    suggestion.example_flag,
                )
                for suggestion in proposal.suggestions
            },
            {
                ("general", "General", "first", "corpus", "General"),
                ("general", "General", "second", "corpus", "General"),
            },
        )
        self.assertEqual(corpus.preflights, 1)
        self.assertEqual(len(corpus.queries), 1)
        query = corpus.queries[0]
        self.assertEqual(query.enabled_source_ids, frozenset(release.source_ids))
        self.assertEqual(query.validation_mode, "caller_owned")
        self.assertEqual(query.max_results_per_source, release.max_results_per_source)
        self.assertEqual(analyzer.prepares, 1)
        self.assertEqual(analyzer.analyses, 2)
        self.assertEqual(reviewer.verifications, 1)
        self.assertEqual(reviewer.reviews, 1)
        self.assertEqual(len(cache.values), 1)
        self.assertEqual(
            service.qualification_trace_sink.traces,
            [
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.CANDIDATE_SCREEN,
                    2,
                    2,
                    0,
                ),
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.PROPOSAL,
                    2,
                    2,
                    0,
                ),
            ],
        )
        fields = evidence.events[-1][1]
        self.assertEqual(
            set(fields),
            {
                "profile_id",
                "language_pack_id",
                "card_template_id",
                "user_id",
                "entrypoint",
                "status",
                "reason",
                "suggestion_count",
                "abstention_count",
                "elapsed_ms",
                "cache_hit",
                "policy_version",
                "model_digest",
                "corpus_release_id",
            },
        )
        self.assertNotIn("\u8a5e", repr(fields))

    def test_two_candidate_review_recovers_all_three_senses_after_first_veto(
        self,
    ) -> None:
        service, _, corpus, _, _, _, evidence = _service()
        definitions = ("first meaning", "second meaning", "third meaning")
        sentences = (
            ("\u8a5e\u662f\u7b2c\u4e00\u500b\u4e3b\u4f8b\u53e5\u3002", "\u8a5e\u662f\u7b2c\u4e00\u500b\u5099\u7528\u4f8b\u53e5\u3002"),
            ("\u8a5e\u662f\u7b2c\u4e8c\u500b\u4e3b\u4f8b\u53e5\u3002", "\u8a5e\u662f\u7b2c\u4e8c\u500b\u5099\u7528\u4f8b\u53e5\u3002"),
            ("\u8a5e\u662f\u7b2c\u4e09\u500b\u4e3b\u4f8b\u53e5\u3002", "\u8a5e\u662f\u7b2c\u4e09\u500b\u5099\u7528\u4f8b\u53e5\u3002"),
        )
        corpus.candidates = tuple(
            replace(
                corpus.candidates[0],
                text=sentence,
                translation=definition,
                score=10.0 - alternative_index,
                ref=f"sense-{sense_index + 1}-candidate-{alternative_index + 1}",
            )
            for sense_index, (definition, sense_sentences) in enumerate(
                zip(definitions, sentences, strict=True)
            )
            for alternative_index, sentence in enumerate(sense_sentences)
        )
        reviewer = _RejectFirstReviewer()
        service.reviewer = reviewer

        proposal = service.propose(_three_sense_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertEqual(len(proposal.suggestions), 3)
        self.assertEqual(len({value.sentence for value in proposal.suggestions}), 3)
        self.assertEqual(
            {value.source_ref for value in proposal.suggestions},
            {
                "sense-1-candidate-2",
                "sense-2-candidate-2",
                "sense-3-candidate-2",
            },
        )
        self.assertEqual(len(reviewer.review_cases), 6)
        coverage = next(
            dict(fields)
            for event, fields in evidence.events
            if event == "auto_split_candidate_coverage"
        )
        self.assertEqual(
            {
                key: coverage[key]
                for key in (
                    "review_case_count",
                    "assigned_sense_count",
                    "fallback_suggestion_count",
                    "exhausted_sense_count",
                )
            },
            {
                "review_case_count": 6,
                "assigned_sense_count": 3,
                "fallback_suggestion_count": 3,
                "exhausted_sense_count": 0,
            },
        )
        self.assertNotIn("\u8a5e", repr(coverage))

    def test_fallback_slots_diversify_identically_ranked_untranslated_rows(
        self,
    ) -> None:
        service, _, corpus, analyzer, _, _, _ = _service()
        request = _three_sense_request()
        corpus.candidates = tuple(
            replace(
                corpus.candidates[0],
                text=sentence,
                translation="",
                score=score,
                ref=source_ref,
            )
            for sentence, score, source_ref in (
                ("\u8a5e\u51fa\u73fe\u5728\u5171\u7528\u7684\u4e3b\u8981\u4f8b\u53e5\u88e1\u3002", 100.0, "shared"),
                ("\u8a5e\u5c0d\u61c9\u7b2c\u4e00\u500b\u7368\u7acb\u8a9e\u5883\u3002", 90.0, "sense-1"),
                ("\u8a5e\u5c0d\u61c9\u7b2c\u4e8c\u500b\u7368\u7acb\u8a9e\u5883\u3002", 80.0, "sense-2"),
                ("\u8a5e\u5c0d\u61c9\u7b2c\u4e09\u500b\u7368\u7acb\u8a9e\u5883\u3002", 70.0, "sense-3"),
            )
        )
        reviewer = _SenseSpecificFallbackReviewer(
            {
                sense.sense_id: f"sense-{index}"
                for index, sense in enumerate(request.senses, 1)
            }
        )
        service.reviewer = reviewer

        proposal = service.propose(request)

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertEqual(
            {suggestion.source_ref for suggestion in proposal.suggestions},
            {"sense-1", "sense-2", "sense-3"},
        )
        self.assertEqual(analyzer.analyses, 4)
        self.assertEqual(len(reviewer.review_cases), 6)
        self.assertEqual(
            [
                review_case.candidate.source_ref
                for review_case in reviewer.review_cases
            ],
            ["shared", "sense-1", "shared", "sense-2", "shared", "sense-3"],
        )
        self.assertEqual(
            [review_case.candidate_rank for review_case in reviewer.review_cases],
            [0, 1, 0, 1, 0, 1],
        )
        self.assertEqual(
            [review_case.case_id for review_case in reviewer.review_cases],
            [
                request.senses[0].sense_id,
                f"{request.senses[0].sense_id}:candidate:2",
                request.senses[1].sense_id,
                f"{request.senses[1].sense_id}:candidate:2",
                request.senses[2].sense_id,
                f"{request.senses[2].sense_id}:candidate:2",
            ],
        )

    def test_exhausted_review_shortlists_return_explicit_content_feedback(
        self,
    ) -> None:
        service, _, _, _, _, cache, evidence = _service()
        reviewer = _RejectAllReviewer()
        service.reviewer = reviewer

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.ABSTAINED)
        self.assertEqual(len(reviewer.review_cases), 4)
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.REVIEWED_CANDIDATES_EXHAUSTED},
        )
        self.assertTrue(
            all(len(value.review_candidates) == 2 for value in proposal.abstentions)
        )
        self.assertTrue(
            all(
                candidate.reason_code is AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
                for value in proposal.abstentions
                for candidate in value.review_candidates
            )
        )
        self.assertTrue(
            all(
                (
                    candidate.source_id,
                    candidate.source_label,
                    candidate.example_source,
                    candidate.example_flag,
                )
                == ("general", "General", "corpus", "General")
                for value in proposal.abstentions
                for candidate in value.review_candidates
            )
        )
        self.assertEqual(len(cache.values), 1)
        coverage = next(
            dict(fields)
            for event, fields in evidence.events
            if event == "auto_split_candidate_coverage"
        )
        self.assertEqual(coverage["exhausted_sense_count"], 2)

    def test_exhausted_automatic_review_retains_five_ranked_manual_fallbacks(
        self,
    ) -> None:
        service, release, corpus, _, _, _, _ = _service()
        request = _request()
        corpus.candidates = tuple(
            replace(
                corpus.candidates[0],
                text=(
                    f"\u8a5e\u5728\u7b2c{sense_index + 1}\u7d44\u7684"
                    f"\u7b2c{candidate_index + 1}\u500b\u4f8b\u53e5\u4e2d\u51fa\u73fe\u3002"
                ),
                translation=definition,
                score=100.0 - candidate_index,
                ref=f"sense-{sense_index + 1}-manual-{candidate_index + 1}",
            )
            for sense_index, definition in enumerate(
                ("first meaning", "second meaning")
            )
            for candidate_index in range(
                release.maximum_manual_review_candidates_per_sense
            )
        )
        reviewer = _RejectAllReviewer()
        service.reviewer = reviewer

        proposal = service.propose(request)

        self.assertIs(proposal.status, AutoSplitProposalStatus.ABSTAINED)
        self.assertEqual(len(reviewer.review_cases), 4)
        for abstention in proposal.abstentions:
            with self.subTest(sense_id=abstention.sense_id):
                self.assertEqual(len(abstention.review_candidates), 5)
                self.assertEqual(
                    [candidate.candidate_rank for candidate in abstention.review_candidates],
                    [0, 1, 2, 3, 4],
                )
                self.assertEqual(
                    [
                        candidate.reason_code
                        for candidate in abstention.review_candidates
                    ],
                    [
                        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                        AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
                        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
                        AutoSplitReasonCode.MANUAL_REVIEW_REQUIRED,
                    ],
                )
        self.assertIs(validate_proposal(request, proposal, service.release), proposal)

    def test_operational_review_failure_cannot_be_hidden_by_an_accepted_fallback(
        self,
    ) -> None:
        service, _, _, _, _, cache, _ = _service()
        service.reviewer = _OperationalFirstReviewer()

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE},
        )
        self.assertEqual(cache.values, {})

    def test_rejected_review_without_a_reason_fails_as_an_invalid_response(
        self,
    ) -> None:
        service, _, _, _, _, cache, _ = _service()
        service.reviewer = _MissingReasonReviewer()

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE},
        )
        self.assertEqual(cache.values, {})

    def test_untranslated_high_score_rows_can_match_with_blank_display_translation(self) -> None:
        service, _, corpus, _, reviewer, _, _ = _service()
        corpus.candidates = (
            replace(
                corpus.candidates[0],
                text="\u8a5e\u7684\u767e\u79d1\u689d\u76ee\u3002",
                translation="",
                score=1_000.0,
                ref="untranslated-high-score",
            ),
            *corpus.candidates,
        )

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertEqual(len(proposal.suggestions), 2)
        untranslated = next(
            value
            for value in proposal.suggestions
            if value.sentence == "\u8a5e\u7684\u767e\u79d1\u689d\u76ee\u3002"
        )
        self.assertEqual(untranslated.translation, "")
        self.assertEqual(reviewer.reviews, 1)

    def test_deterministic_rejection_falls_through_to_lower_ranked_candidate(
        self,
    ) -> None:
        service, _, corpus, analyzer, reviewer, _, _ = _service()
        corpus.candidates = (
            replace(
                corpus.candidates[0],
                text="\u8a5e\u5728\u9019\u500b\u53e5\u5b50\u88e1\u5f88\u6e05\u695a\u3002",
                translation="The word is clear in this sentence.",
                score=1_000.0,
                ref="deterministic-reject",
            ),
            *corpus.candidates,
        )
        service.deterministic_policy = _RejectFirstDeterministic()

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertNotIn(
            "\u8a5e\u5728\u9019\u500b\u53e5\u5b50\u88e1\u5f88\u6e05\u695a\u3002",
            {value.sentence for value in proposal.suggestions},
        )
        self.assertEqual(analyzer.analyses, 3)
        self.assertEqual(reviewer.reviews, 1)

    def test_one_reviewable_sense_returns_a_partial_ready_partition(
        self,
    ) -> None:
        service, _, corpus, _, reviewer, cache, _ = _service()
        corpus.candidates = corpus.candidates[:1]
        request = _request()

        proposal = service.propose(request)

        self.assertIs(proposal.status, AutoSplitProposalStatus.READY)
        self.assertEqual(
            [value.sense_id for value in proposal.suggestions],
            [request.senses[0].sense_id],
        )
        reasons = {
            value.sense_id: value.reason_code for value in proposal.abstentions
        }
        self.assertEqual(
            reasons[request.senses[1].sense_id],
            AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE,
        )
        self.assertEqual(reviewer.reviews, 1)
        self.assertEqual(len(cache.values), 1)
        self.assertEqual(
            service.qualification_trace_sink.traces,
            [
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.CANDIDATE_SCREEN,
                    2,
                    2,
                    0,
                ),
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.PROPOSAL,
                    2,
                    1,
                    1,
                    ((AutoSplitReasonCode.DUPLICATE_SIBLING_SENTENCE, 1),),
                ),
            ],
        )

    def test_zero_content_matches_returns_reviewable_per_sense_abstentions(
        self,
    ) -> None:
        service, _, corpus, _, reviewer, cache, _ = _service()
        corpus.candidates = ()
        corpus.source_reports = tuple(
            replace(
                report,
                status="miss",
                scored_candidates=0,
                accepted_candidates=0,
            )
            for report in corpus.source_reports
        )
        request = _request()

        proposal = service.propose(request)

        self.assertIs(proposal.status, AutoSplitProposalStatus.ABSTAINED)
        self.assertEqual(
            [value.sense_id for value in proposal.abstentions],
            [value.sense_id for value in request.senses],
        )
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.NO_CORPUS_CANDIDATE},
        )
        self.assertEqual(reviewer.reviews, 0)
        self.assertEqual(len(cache.values), 1)

    def test_valid_cache_hit_checks_corpus_identity_but_bypasses_model_runtime(
        self,
    ) -> None:
        service, release, corpus, analyzer, reviewer, cache, _ = _service()
        request = _request()
        suggestions = tuple(
            AutoSplitExampleSuggestion(
                sense_id=sense.sense_id,
                sentence=f"\u8a5e\u7684\u4f8b\u53e5{index}\u3002",
                translation=f"Example {index}.",
                source_id="general",
                source_label="General",
                source_ref=str(index),
                example_source="corpus",
                example_flag="General",
                matched_target="\u8a5e",
                gate_codes=release.required_gates,
            )
            for index, sense in enumerate(request.senses, 1)
        )
        cached = AutoSplitProposal(
            AutoSplitProposalStatus.READY,
            suggestions,
            (),
            release.policy_version,
            release.model_name,
            release.model_digest,
            release.hanlp_analyzer_identity,
            release.hanlp_artifact_sha256,
            release.corpus_release_id,
        )
        cache.values[
            auto_split_cache_key(request, profile_id="profile", release=release)
        ] = cached

        proposal = service.propose(request)

        self.assertTrue(proposal.cache_hit)
        self.assertEqual(corpus.preflights, 1)
        self.assertEqual(corpus.queries, [])
        self.assertEqual(analyzer.prepares, 0)
        self.assertEqual(reviewer.verifications, 0)

    def test_noncanonical_corpus_metadata_fails_before_candidate_review(self) -> None:
        for label, changes in (
            ("unknown source identity", {"source_id": "unexpected"}),
            ("non-corpus source", {"example_source": "General"}),
            ("invented flag", {"example_flag": "Auto-split reviewed"}),
            (
                "unrecognized source label",
                {
                    "source": "unknown",
                    "example_source": "corpus",
                    "example_flag": "unknown",
                },
            ),
        ):
            with self.subTest(label=label):
                service, _, corpus, analyzer, reviewer, cache, _ = _service()
                corpus.candidates = (
                    replace(corpus.candidates[0], **changes),
                    corpus.candidates[1],
                )

                proposal = service.propose(_request())

                self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
                self.assertEqual(
                    {value.reason_code for value in proposal.abstentions},
                    {AutoSplitReasonCode.INVALID_PROVIDER_RESPONSE},
                )
                self.assertEqual(analyzer.analyses, 0)
                self.assertEqual(reviewer.reviews, 0)
                self.assertEqual(cache.values, {})

    def test_identity_drift_fails_closed_and_is_not_cached(self) -> None:
        service, _, corpus, analyzer, reviewer, cache, _ = _service()
        corpus.release_id = "c" * 64

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.CORPUS_IDENTITY_MISMATCH},
        )
        self.assertEqual(analyzer.prepares, 0)
        self.assertEqual(reviewer.verifications, 0)
        self.assertEqual(cache.values, {})

    def test_lookup_failure_is_classified_as_corpus_not_ollama(self) -> None:
        service, _, _, analyzer, reviewer, cache, _ = _service()
        service.corpus_lookup = _FailingLookup()

        proposal = service.propose(_request())

        self.assertIs(proposal.status, AutoSplitProposalStatus.FAILED)
        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.CORPUS_UNAVAILABLE},
        )
        self.assertEqual(analyzer.prepares, 1)
        self.assertEqual(reviewer.verifications, 1)
        self.assertEqual(cache.values, {})

    def test_partial_source_failure_with_candidates_fails_closed(self) -> None:
        service, _, corpus, analyzer, reviewer, cache, _ = _service()
        corpus.source_reports = (
            *corpus.source_reports[:-1],
            replace(
                corpus.source_reports[-1],
                status="service_unavailable",
                error="source failed",
                failure_kind="transport",
            ),
        )

        proposal = service.propose(_request())

        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.CORPUS_UNAVAILABLE},
        )
        self.assertEqual(analyzer.analyses, 0)
        self.assertEqual(reviewer.reviews, 0)
        self.assertEqual(cache.values, {})

    def test_returned_timeout_precedes_release_identity_classification(self) -> None:
        service, _, corpus, analyzer, reviewer, cache, _ = _service()
        corpus.result_release_id = ""
        corpus.source_reports = tuple(
            replace(
                report,
                status="timeout",
                skipped=True,
                timed_out=True,
                failure_kind="timeout",
            )
            for report in corpus.source_reports
        )

        proposal = service.propose(_request())

        self.assertEqual(
            {value.reason_code for value in proposal.abstentions},
            {AutoSplitReasonCode.DEADLINE_EXCEEDED},
        )
        self.assertEqual(analyzer.analyses, 0)
        self.assertEqual(reviewer.reviews, 0)
        self.assertEqual(cache.values, {})

    def test_inexact_source_report_coverage_fails_closed(self) -> None:
        for label, reports in (
            ("missing", _service()[2].source_reports[:-1]),
            (
                "duplicate",
                (
                    *_service()[2].source_reports,
                    _service()[2].source_reports[0],
                ),
            ),
            (
                "unexpected",
                (
                    *_service()[2].source_reports[:-1],
                    replace(
                        _service()[2].source_reports[-1],
                        source_id="unexpected",
                    ),
                ),
            ),
        ):
            with self.subTest(label=label):
                service, _, corpus, analyzer, reviewer, cache, _ = _service()
                corpus.source_reports = reports

                proposal = service.propose(_request())

                self.assertEqual(
                    {value.reason_code for value in proposal.abstentions},
                    {AutoSplitReasonCode.CORPUS_UNAVAILABLE},
                )
                self.assertEqual(analyzer.analyses, 0)
                self.assertEqual(reviewer.reviews, 0)
                self.assertEqual(cache.values, {})


if __name__ == "__main__":
    unittest.main()
