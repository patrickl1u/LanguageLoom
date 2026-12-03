from __future__ import annotations

from dataclasses import replace
import json
import time
import unittest
from unittest.mock import patch

from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitQualificationSemanticFailureCount,
    AutoSplitQualificationSemanticOperation,
    AutoSplitQualificationSemanticPredicate,
    AutoSplitQualificationStage,
    AutoSplitQualificationStageTrace,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.ollama_reviewer import (
    CRITIC_SYSTEM_PROMPT,
    REVIEWER_A_SYSTEM_PROMPT,
    REVIEWER_B_SYSTEM_PROMPT,
    TARGET_ABSENT_REVIEWER_SYSTEM_PROMPT,
    OllamaAutoSplitCandidateReviewer,
    OllamaAutoSplitIdentityMismatchError,
    OllamaAutoSplitInvalidResponseError,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.content.llm.ollama import OllamaModelIdentity


def _review_cases() -> tuple[AutoSplitReviewCase, ...]:
    senses = (
        AutoSplitSenseInput("sense-a", "noun", "first"),
        AutoSplitSenseInput("sense-b", "noun", "second"),
    )
    return (
        AutoSplitReviewCase(
            "case-a",
            "\u8a5e",
            "sense-a",
            senses,
            AutoSplitCorpusCandidate(
                "\u9019\u500b\u8a5e\u7684\u610f\u601d\u5f88\u6e05\u695a\u3002",
                "The meaning of this word is clear.",
                "general",
                "General",
                "ref-a",
                "corpus",
                "General",
                "\u8a5e",
                "\u8a5e",
            ),
            0,
        ),
        AutoSplitReviewCase(
            "case-b",
            "\u8a5e",
            "sense-b",
            senses,
            AutoSplitCorpusCandidate(
                "\u9019\u500b\u8a5e\u9084\u6709\u53e6\u4e00\u500b\u610f\u601d\u3002",
                "This word also has another meaning.",
                "general",
                "General",
                "ref-b",
                "corpus",
                "General",
                "\u8a5e",
                "\u8a5e",
            ),
            0,
        ),
    )


def _ranked_review_cases() -> tuple[AutoSplitReviewCase, ...]:
    first, second = _review_cases()
    return (
        first,
        replace(
            first,
            case_id=f"{first.case_id}:candidate:2",
            candidate=replace(first.candidate, source_ref="ref-a-fallback"),
            candidate_rank=1,
        ),
        second,
        replace(
            second,
            case_id=f"{second.case_id}:candidate:2",
            candidate=replace(second.candidate, source_ref="ref-b-fallback"),
            candidate_rank=1,
        ),
    )


class _Client:
    def __init__(self, *, digest: str) -> None:
        self.digest = digest
        self.operations: list[tuple[str, dict[str, float | int]]] = []
        self.system_prompts: list[str] = []
        self.case_ids_by_operation: list[tuple[str, tuple[str, ...]]] = []
        self.operation_deadlines: list[float] = []
        self.preloads: list[
            tuple[str, str, dict[str, float | int], float, float]
        ] = []
        self.unloads: list[str] = []
        self.unload_calls: list[tuple[str, float, float]] = []

    def model_identity(self, model: str, **kwargs: object) -> OllamaModelIdentity:
        del kwargs
        return OllamaModelIdentity(model, self.digest)

    def preload(
        self,
        *,
        operation: str,
        model: str,
        options: dict[str, float | int],
        timeout_seconds: float,
        deadline_monotonic: float,
    ) -> None:
        self.preloads.append(
            (operation, model, options, timeout_seconds, deadline_monotonic)
        )

    def schema_chat(
        self,
        *,
        operation: str,
        options: dict[str, float | int],
        messages: tuple[dict[str, str], ...],
        **kwargs: object,
    ) -> dict[str, object]:
        raw_deadline = kwargs["deadline_monotonic"]
        assert isinstance(raw_deadline, (int, float))
        self.operation_deadlines.append(float(raw_deadline))
        self.system_prompts.append(str(messages[0]["content"]))
        self.operations.append((operation, options))
        payload = json.loads(messages[1]["content"].split("\n", 1)[1])
        cases = payload["cases"]
        self.case_ids_by_operation.append(
            (operation, tuple(value["case_id"] for value in cases))
        )
        if "critic" in operation:
            return {
                "d": [
                    {
                        "c": value["case_index"],
                        "s": value["selected_sense_index"],
                        "v": True,
                        "q": True,
                        "i": True,
                    }
                    for value in cases
                ]
            }
        return {
            "d": [
                self._review_decision(
                    value,
                    accepted=operation != "auto_split_target_absent",
                )
                for value in cases
            ]
        }

    def _review_decision(
        self,
        case: dict[str, object],
        *,
        accepted: bool,
    ) -> dict[str, object]:
        return {
            "c": case["case_index"],
            "s": case["selected_sense_index"],
            "a": accepted,
            "i": accepted,
            "p": accepted,
            "q": accepted,
            "x": accepted,
            "n": accepted,
            "g": accepted,
            "l": accepted,
        }

    def unload(
        self,
        *,
        operation: str,
        timeout_seconds: float,
        deadline_monotonic: float,
        **kwargs: object,
    ) -> None:
        del kwargs
        self.unloads.append(operation)
        self.unload_calls.append(
            (operation, timeout_seconds, deadline_monotonic)
        )


class _FailingClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        del kwargs
        raise RuntimeError("review transport failed")


class _FirstCaseVetoClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] == "auto_split_reviewer_b":
            decisions = value["d"]
            assert isinstance(decisions, list)
            first = decisions[0]
            assert isinstance(first, dict)
            for field in tuple(first):
                if field not in {"c", "s"}:
                    first[field] = False
        return value


class _PrimaryLateVetoClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] != "auto_split_reviewer_a":
            return value
        decisions = value["d"]
        assert isinstance(decisions, list)
        payload = json.loads(
            kwargs["messages"][1]["content"].split("\n", 1)[1]
        )
        cases = payload["cases"]
        if all(":candidate:2" not in case["case_id"] for case in cases):
            first = decisions[0]
            assert isinstance(first, dict)
            for field in tuple(first):
                if field not in {"c", "s"}:
                    first[field] = False
        return value


class _ReorderedResponseClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        decisions = value["d"]
        assert isinstance(decisions, list)
        decisions.reverse()
        return value


class _WrongTargetAbsentSenseClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] == "auto_split_target_absent":
            decisions = value["d"]
            assert isinstance(decisions, list)
            first = decisions[0]
            assert isinstance(first, dict)
            first["s"] = 1
        return value


class _TargetAbsentAcceptedClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] == "auto_split_target_absent":
            decisions = value["d"]
            assert isinstance(decisions, list)
            for decision in decisions:
                assert isinstance(decision, dict)
                for field in tuple(decision):
                    if field not in {"c", "s"}:
                        decision[field] = True
        return value


class _ContradictoryTargetAbsentClient(_Client):
    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] == "auto_split_target_absent":
            decisions = value["d"]
            assert isinstance(decisions, list)
            for decision in decisions:
                assert isinstance(decision, dict)
                decision["i"] = True
        return value


class _PredicateFailureClient(_Client):
    def __init__(
        self,
        *,
        digest: str,
        operation: str,
        wire_field: str,
        value: bool,
    ) -> None:
        super().__init__(digest=digest)
        self.failure_operation = operation
        self.wire_field = wire_field
        self.value = value

    def schema_chat(self, **kwargs: object) -> dict[str, object]:
        value = super().schema_chat(**kwargs)
        if kwargs["operation"] == self.failure_operation:
            decisions = value["d"]
            assert isinstance(decisions, list)
            first = decisions[0]
            assert isinstance(first, dict)
            first[self.wire_field] = self.value
        return value


class _QualificationTrace:
    def __init__(self) -> None:
        self.traces: list[AutoSplitQualificationStageTrace] = []

    def record(self, trace: AutoSplitQualificationStageTrace) -> None:
        self.traces.append(trace)


class OllamaAutoSplitCandidateReviewerTests(unittest.TestCase):
    def test_shared_diagnostics_never_unload_on_success_failure_or_interrupt(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        for failure in (None, RuntimeError("transport"), TimeoutError(), KeyboardInterrupt()):
            with self.subTest(failure=type(failure).__name__):
                client = _Client(digest=release.model_digest)
                reviewer = OllamaAutoSplitCandidateReviewer(
                    client, release, _QualificationTrace(), unload_after_review=False,
                )
                deadline = time.monotonic() + 10
                if failure is None:
                    outcomes = reviewer.review_many(_review_cases(), deadline_monotonic=deadline)
                    self.assertTrue(all(outcome.accepted for outcome in outcomes))
                else:
                    with (
                        patch.object(client, "schema_chat", side_effect=failure),
                        self.assertRaises(type(failure)),
                    ):
                        reviewer.review_many(_review_cases(), deadline_monotonic=deadline)
                self.assertEqual(client.unloads, [])

    def test_every_semantic_stage_isolates_fallbacks_from_primary_decisions(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _Client(digest=release.model_digest)

        outcomes = OllamaAutoSplitCandidateReviewer(
            client, release, _QualificationTrace()
        ).review_many(
            _ranked_review_cases(),
            deadline_monotonic=time.monotonic() + 10,
        )

        for operation in {
            operation for operation, _case_ids in client.case_ids_by_operation
        }:
            with self.subTest(operation=operation):
                batches = [
                    case_ids
                    for found_operation, case_ids in client.case_ids_by_operation
                    if found_operation == operation
                ]
                self.assertEqual(len(batches), 2)
                self.assertTrue(
                    all(":candidate:2" not in case_id for case_id in batches[0])
                )
                self.assertTrue(
                    all(":candidate:2" in case_id for case_id in batches[1])
                )
        self.assertTrue(all(outcome.accepted for outcome in outcomes))

    def test_late_primary_veto_does_not_reject_its_isolated_fallback(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE

        outcomes = OllamaAutoSplitCandidateReviewer(
            _PrimaryLateVetoClient(digest=release.model_digest),
            release,
            _QualificationTrace(),
        ).review_many(
            _ranked_review_cases(),
            deadline_monotonic=time.monotonic() + 10,
        )

        self.assertEqual(
            [outcome.accepted for outcome in outcomes],
            [False, True, True, True],
        )
        self.assertIs(
            outcomes[0].reason_code,
            AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        )

    def test_exact_sequence_uses_pinned_seeds_contexts_and_final_unload(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _Client(digest=release.model_digest)
        trace = _QualificationTrace()
        reviewer = OllamaAutoSplitCandidateReviewer(client, release, trace)

        reviewer.verify_model(deadline_monotonic=time.monotonic() + 10)
        preload_deadline = time.monotonic() + 10
        reviewer.preload_model(deadline_monotonic=preload_deadline)
        family_deadline = time.monotonic() + 10
        outcomes = reviewer.review_many(
            _review_cases(), deadline_monotonic=family_deadline
        )

        self.assertEqual(len(outcomes), 2)
        for outcome in outcomes:
            self.assertTrue(outcome.accepted)
            self.assertEqual(
                set(outcome.gate_codes),
                {
                    AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,
                    AutoSplitGateCode.SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED,
                    AutoSplitGateCode.REVIEWER_A_IDENTITY_PASSED,
                    AutoSplitGateCode.METAMORPHIC_POLICY_PASSED,
                    AutoSplitGateCode.TARGET_ABSENT_CHECK_PASSED,
                    AutoSplitGateCode.SEMANTIC_CRITIC_CONSENSUS_PASSED,
                },
            )
        self.assertEqual(
            [name for name, _ in client.operations],
            [
                "auto_split_reviewer_b",
                "auto_split_first_critic",
                "auto_split_reviewer_a",
                "auto_split_metamorphic_exact_repeat",
                "auto_split_metamorphic_sense_order_reversed",
                "auto_split_metamorphic_sense_index_permuted",
                "auto_split_metamorphic_unrelated_distractor",
                "auto_split_target_absent",
                "auto_split_consensus_critic",
            ],
        )
        self.assertEqual(
            [options["seed"] for _, options in client.operations],
            [503, 7, 401, 763, 763, 763, 763, 763, 1016],
        )
        self.assertEqual(
            [options["num_ctx"] for _, options in client.operations],
            [12288] * 9,
        )
        self.assertEqual(client.unloads, ["auto_split_unload_complete"])
        self.assertEqual(len(client.preloads), 1)
        self.assertEqual(
            client.preloads[0][:2],
            ("auto_split_model_preload", release.model_name),
        )
        self.assertEqual(
            client.preloads[0][2],
            {
                **dict(release.reviewer_options),
                "seed": release.reviewer_b_seed,
                "num_ctx": release.reviewer_context_size,
            },
        )
        self.assertGreater(client.preloads[0][3], 0)
        self.assertEqual(client.preloads[0][4], preload_deadline)
        self.assertEqual(
            trace.traces,
            [
                AutoSplitQualificationStageTrace(stage, 2, 2, 0)
                for stage in (
                    AutoSplitQualificationStage.REVIEWER_B,
                    AutoSplitQualificationStage.FIRST_CRITIC,
                    AutoSplitQualificationStage.REVIEWER_A,
                    AutoSplitQualificationStage.METAMORPHIC,
                    AutoSplitQualificationStage.TARGET_ABSENT,
                    AutoSplitQualificationStage.CONSENSUS,
                )
            ],
        )
        self.assertNotIn("case-a", repr(trace.traces))
        self.assertNotIn("sense-a", repr(trace.traces))
        self.assertNotIn("\u8a5e", repr(trace.traces))
        operation_deadline = (
            family_deadline - release.ollama_unload_reserve_seconds
        )
        self.assertEqual(client.operation_deadlines, [operation_deadline] * 9)
        self.assertEqual(client.unload_calls[0][2], family_deadline)
        self.assertTrue(
            all(
                len(case_ids) == 2
                for _, case_ids in client.case_ids_by_operation
            )
        )
        self.assertEqual(
            client.system_prompts,
            [
                REVIEWER_B_SYSTEM_PROMPT,
                CRITIC_SYSTEM_PROMPT,
                REVIEWER_A_SYSTEM_PROMPT,
                REVIEWER_A_SYSTEM_PROMPT,
                REVIEWER_A_SYSTEM_PROMPT,
                REVIEWER_A_SYSTEM_PROMPT,
                REVIEWER_A_SYSTEM_PROMPT,
                TARGET_ABSENT_REVIEWER_SYSTEM_PROMPT,
                CRITIC_SYSTEM_PROMPT,
            ],
        )
        self.assertIn("contrast-first method", client.system_prompts[0])
        self.assertIn("literal-evidence-first method", client.system_prompts[2])
        self.assertIn("never copy accepted", client.system_prompts[0])
        self.assertIn("normal Chinese subject or topic omission", client.system_prompts[0])
        self.assertIn("ordinary simple example can be useful", client.system_prompts[0])
        for field in (
            "independent_lexeme",
            "part_of_speech_match",
            "complete_clause",
            "context_independent",
            "natural_enough",
            "generalizable",
            "learner_useful",
        ):
            with self.subTest(field=field):
                self.assertIn(f"{field} means", client.system_prompts[0])
        self.assertIn("sense-list order", client.system_prompts[0])
        self.assertIn("c=case_index", client.system_prompts[0])
        self.assertEqual(client.system_prompts[1], CRITIC_SYSTEM_PROMPT)
        self.assertIn("q=example_quality_confirmed", client.system_prompts[1])
        self.assertEqual(
            client.system_prompts[7], TARGET_ABSENT_REVIEWER_SYSTEM_PROMPT
        )
        self.assertNotIn("literal-evidence-first method", client.system_prompts[7])
        self.assertIn("shared quality rubric", client.system_prompts[7])
        self.assertIn(
            "metadata does not prove that it occurs",
            client.system_prompts[7],
        )
        self.assertIn("pronouns, and paraphrases", client.system_prompts[7])
        self.assertTrue(all("translation" not in value for value in client.system_prompts))
        self.assertEqual(client.system_prompts[8], CRITIC_SYSTEM_PROMPT)

    def test_review_failure_still_unloads_once(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _FailingClient(digest=release.model_digest)

        with self.assertRaisesRegex(RuntimeError, "review transport failed"):
            OllamaAutoSplitCandidateReviewer(
                client, release, _QualificationTrace()
            ).review_many(
                _review_cases(), deadline_monotonic=time.monotonic() + 10
            )

        self.assertEqual(client.unloads, ["auto_split_unload_after_failure"])

    def test_target_absent_acceptance_vetoes_family_before_consensus(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _TargetAbsentAcceptedClient(digest=release.model_digest)

        outcomes = OllamaAutoSplitCandidateReviewer(
            client, release, _QualificationTrace()
        ).review_many(_review_cases(), deadline_monotonic=time.monotonic() + 10)

        self.assertEqual(len(outcomes), 2)
        self.assertTrue(all(not outcome.accepted for outcome in outcomes))
        self.assertTrue(
            all(
                outcome.reason_code
                is AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
                for outcome in outcomes
            )
        )
        self.assertEqual(
            [operation for operation, _ in client.operations],
            [
                "auto_split_reviewer_b",
                "auto_split_first_critic",
                "auto_split_reviewer_a",
                "auto_split_metamorphic_exact_repeat",
                "auto_split_metamorphic_sense_order_reversed",
                "auto_split_metamorphic_sense_index_permuted",
                "auto_split_metamorphic_unrelated_distractor",
                "auto_split_target_absent",
            ],
        )
        self.assertEqual(client.unloads, ["auto_split_unload_complete"])

    def test_target_absent_contradiction_vetoes_family_before_consensus(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _ContradictoryTargetAbsentClient(digest=release.model_digest)

        trace = _QualificationTrace()
        outcomes = OllamaAutoSplitCandidateReviewer(
            client, release, trace
        ).review_many(_review_cases(), deadline_monotonic=time.monotonic() + 10)

        self.assertTrue(all(not outcome.accepted for outcome in outcomes))
        self.assertTrue(
            all(
                outcome.reason_code
                is AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO
                for outcome in outcomes
            )
        )
        self.assertNotIn(
            "auto_split_consensus_critic",
            [operation for operation, _ in client.operations],
        )
        self.assertEqual(client.unloads, ["auto_split_unload_complete"])
        self.assertEqual(
            trace.traces[-2:],
            [
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.TARGET_ABSENT,
                    2,
                    0,
                    2,
                    (
                        (
                            AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
                            2,
                        ),
                    ),
                    (
                        AutoSplitQualificationSemanticFailureCount(
                            AutoSplitQualificationSemanticOperation.TARGET_ABSENT,
                            (
                                AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME
                            ),
                            2,
                        ),
                    ),
                ),
                AutoSplitQualificationStageTrace(
                    AutoSplitQualificationStage.CONSENSUS,
                    0,
                    0,
                    0,
                ),
            ],
        )

    def test_semantic_failures_are_closed_anonymous_operation_predicate_counts(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        cases = (
            (
                "auto_split_reviewer_b",
                "n",
                False,
                AutoSplitQualificationStage.REVIEWER_B,
                AutoSplitQualificationSemanticOperation.REVIEWER_B,
                AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
            ),
            (
                "auto_split_first_critic",
                "i",
                False,
                AutoSplitQualificationStage.FIRST_CRITIC,
                AutoSplitQualificationSemanticOperation.FIRST_CRITIC,
                (
                    AutoSplitQualificationSemanticPredicate.IDENTITY_ALIGNMENT_CONFIRMED
                ),
            ),
            (
                "auto_split_reviewer_a",
                "p",
                False,
                AutoSplitQualificationStage.REVIEWER_A,
                AutoSplitQualificationSemanticOperation.REVIEWER_A,
                AutoSplitQualificationSemanticPredicate.PART_OF_SPEECH_MATCH,
            ),
            (
                "auto_split_metamorphic_exact_repeat",
                "a",
                False,
                AutoSplitQualificationStage.METAMORPHIC,
                (
                    AutoSplitQualificationSemanticOperation.METAMORPHIC_EXACT_REPEAT
                ),
                AutoSplitQualificationSemanticPredicate.ACCEPTED,
            ),
            (
                "auto_split_metamorphic_sense_order_reversed",
                "p",
                False,
                AutoSplitQualificationStage.METAMORPHIC,
                (
                    AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_ORDER_REVERSED
                ),
                AutoSplitQualificationSemanticPredicate.PART_OF_SPEECH_MATCH,
            ),
            (
                "auto_split_metamorphic_sense_index_permuted",
                "q",
                False,
                AutoSplitQualificationStage.METAMORPHIC,
                (
                    AutoSplitQualificationSemanticOperation.METAMORPHIC_SENSE_INDEX_PERMUTED
                ),
                AutoSplitQualificationSemanticPredicate.COMPLETE_CLAUSE,
            ),
            (
                "auto_split_metamorphic_unrelated_distractor",
                "n",
                False,
                AutoSplitQualificationStage.METAMORPHIC,
                (
                    AutoSplitQualificationSemanticOperation.METAMORPHIC_UNRELATED_DISTRACTOR
                ),
                AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
            ),
            (
                "auto_split_target_absent",
                "i",
                True,
                AutoSplitQualificationStage.TARGET_ABSENT,
                AutoSplitQualificationSemanticOperation.TARGET_ABSENT,
                AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
            ),
            (
                "auto_split_consensus_critic",
                "v",
                False,
                AutoSplitQualificationStage.CONSENSUS,
                AutoSplitQualificationSemanticOperation.CONSENSUS,
                AutoSplitQualificationSemanticPredicate.CONFIRMED,
            ),
        )
        for (
            operation,
            wire_field,
            value,
            stage,
            semantic_operation,
            predicate,
        ) in cases:
            with self.subTest(operation=operation, predicate=predicate):
                trace = _QualificationTrace()
                outcomes = OllamaAutoSplitCandidateReviewer(
                    _PredicateFailureClient(
                        digest=release.model_digest,
                        operation=operation,
                        wire_field=wire_field,
                        value=value,
                    ),
                    release,
                    trace,
                ).review_many(
                    _review_cases(),
                    deadline_monotonic=time.monotonic() + 10,
                )

                self.assertFalse(outcomes[0].accepted)
                rejecting_trace = next(
                    value for value in trace.traces if value.stage is stage
                )
                self.assertEqual(rejecting_trace.rejected_count, 1)
                self.assertEqual(
                    rejecting_trace.semantic_failure_counts,
                    (
                        AutoSplitQualificationSemanticFailureCount(
                            semantic_operation,
                            predicate,
                            1,
                        ),
                    ),
                )
                self.assertNotIn("case-a", repr(rejecting_trace))
                self.assertNotIn("sense-a", repr(rejecting_trace))
                self.assertNotIn("\u8a5e", repr(rejecting_trace))

    def test_exhausted_operation_deadline_preserves_bounded_unload_time(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _Client(digest=release.model_digest)
        family_deadline = 100.0
        operation_deadline = (
            family_deadline - release.ollama_unload_reserve_seconds
        )

        with patch(
            "anki_builder_app.content.auto_split.ollama_reviewer.time.monotonic",
            side_effect=(operation_deadline, operation_deadline),
        ), self.assertRaisesRegex(TimeoutError, "deadline exceeded"):
            OllamaAutoSplitCandidateReviewer(
                client, release, _QualificationTrace()
            ).review_many(
                _review_cases(), deadline_monotonic=family_deadline
            )

        self.assertEqual(client.operations, [])
        self.assertEqual(client.unloads, ["auto_split_unload_after_failure"])
        operation, timeout_seconds, unload_deadline = client.unload_calls[0]
        self.assertEqual(operation, "auto_split_unload_after_failure")
        self.assertGreater(timeout_seconds, 0)
        self.assertLessEqual(
            timeout_seconds,
            release.ollama_unload_reserve_seconds,
        )
        self.assertEqual(unload_deadline, family_deadline)

    def test_one_veto_does_not_abort_the_other_case_or_start_another_family(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _FirstCaseVetoClient(digest=release.model_digest)
        trace = _QualificationTrace()

        outcomes = OllamaAutoSplitCandidateReviewer(
            client, release, trace
        ).review_many(_review_cases(), deadline_monotonic=time.monotonic() + 10)

        self.assertFalse(outcomes[0].accepted)
        self.assertIs(
            outcomes[0].reason_code,
            AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO,
        )
        self.assertTrue(outcomes[1].accepted)
        self.assertEqual(len(client.operations), 9)
        self.assertEqual(
            client.case_ids_by_operation[0][1],
            ("case-a", "case-b"),
        )
        self.assertTrue(
            all(
                len(case_ids) == 1 and case_ids[0].startswith("case-b")
                for _, case_ids in client.case_ids_by_operation[1:]
            )
        )
        self.assertEqual(client.unloads, ["auto_split_unload_complete"])
        first_trace = trace.traces[0]
        self.assertIs(first_trace.stage, AutoSplitQualificationStage.REVIEWER_B)
        self.assertEqual(
            (
                first_trace.entered_count,
                first_trace.survived_count,
                first_trace.rejected_count,
                first_trace.reason_counts,
            ),
            (
                2,
                1,
                1,
                ((AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO, 1),),
            ),
        )
        self.assertEqual(
            {
                (failure.operation, failure.predicate, failure.count)
                for failure in first_trace.semantic_failure_counts
            },
            {
                (
                    AutoSplitQualificationSemanticOperation.REVIEWER_B,
                    predicate,
                    1,
                )
                for predicate in (
                    AutoSplitQualificationSemanticPredicate.ACCEPTED,
                    AutoSplitQualificationSemanticPredicate.COMPLETE_CLAUSE,
                    AutoSplitQualificationSemanticPredicate.CONTEXT_INDEPENDENT,
                    AutoSplitQualificationSemanticPredicate.GENERALIZABLE,
                    AutoSplitQualificationSemanticPredicate.INDEPENDENT_LEXEME,
                    AutoSplitQualificationSemanticPredicate.LEARNER_USEFUL,
                    AutoSplitQualificationSemanticPredicate.NATURAL_ENOUGH,
                    AutoSplitQualificationSemanticPredicate.PART_OF_SPEECH_MATCH,
                )
            },
        )
        self.assertTrue(
            all(
                value.entered_count == 1
                and value.survived_count == 1
                and value.rejected_count == 0
                for value in trace.traces[1:]
            )
        )

    def test_reordered_batch_response_fails_closed_and_unloads_once(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _ReorderedResponseClient(digest=release.model_digest)

        with self.assertRaises(OllamaAutoSplitInvalidResponseError):
            OllamaAutoSplitCandidateReviewer(
                client, release, _QualificationTrace()
            ).review_many(
                _review_cases(), deadline_monotonic=time.monotonic() + 10
            )

        self.assertEqual(client.unloads, ["auto_split_unload_after_failure"])

    def test_target_absent_sibling_identity_fails_closed_and_unloads_once(
        self,
    ) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        client = _WrongTargetAbsentSenseClient(digest=release.model_digest)

        with self.assertRaises(OllamaAutoSplitInvalidResponseError):
            OllamaAutoSplitCandidateReviewer(
                client, release, _QualificationTrace()
            ).review_many(
                _review_cases(), deadline_monotonic=time.monotonic() + 10
            )

        self.assertEqual(client.unloads, ["auto_split_unload_after_failure"])

    def test_model_digest_mismatch_fails_before_review(self) -> None:
        release = replace(INITIAL_AUTO_SPLIT_POLICY_RELEASE, model_digest="a" * 64)
        client = _Client(digest="b" * 64)

        with self.assertRaises(OllamaAutoSplitIdentityMismatchError):
            OllamaAutoSplitCandidateReviewer(
                client, release, _QualificationTrace()
            ).verify_model(
                deadline_monotonic=time.monotonic() + 2
            )

        self.assertEqual(client.operations, [])
        self.assertEqual(client.unloads, [])


if __name__ == "__main__":
    unittest.main()
