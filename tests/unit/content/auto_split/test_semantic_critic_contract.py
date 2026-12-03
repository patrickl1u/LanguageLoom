from __future__ import annotations

import unittest

from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.semantic_critic_contract import (
    SEMANTIC_CRITIC_JSON_SCHEMA,
    build_semantic_critic_batch_prompt,
    evaluate_semantic_critic_decision,
    parse_semantic_critic_batch_response,
    parse_semantic_critic_response,
    semantic_critic_batch_response_json_schema,
)


def _case() -> AutoSplitReviewCase:
    return AutoSplitReviewCase(
        "case",
        "詞",
        "sense",
        (AutoSplitSenseInput("sense", "noun", "word"),),
        AutoSplitCorpusCandidate(
            "這個詞。",
            "This word.",
            "general",
            "General",
            "ref",
            "corpus",
            "General",
            "詞",
        ),
        0,
    )


def _reviewer() -> AutoSplitReviewerDecision:
    return AutoSplitReviewerDecision(
        True, "sense", True, True, True, True, True, True, True
    )


def _cases() -> tuple[AutoSplitReviewCase, ...]:
    first = _case()
    sibling = AutoSplitSenseInput("sibling", "verb", "to word")
    senses = (*first.senses, sibling)
    return (
        AutoSplitReviewCase(
            "case-a", first.term, "sense", senses, first.candidate, 0
        ),
        AutoSplitReviewCase(
            "case-b",
            first.term,
            "sibling",
            senses,
            AutoSplitCorpusCandidate(
                "我用這個詞。",
                "I use this word.",
                "general",
                "General",
                "ref-b",
                "corpus",
                "General",
                "詞",
            ),
            0,
        ),
    )


def _three_cases() -> tuple[AutoSplitReviewCase, ...]:
    first, second = _cases()
    third_sense = AutoSplitSenseInput("third", "verb", "another meaning")
    senses = (*first.senses, third_sense)
    return (
        AutoSplitReviewCase(
            first.case_id,
            first.term,
            first.selected_sense_id,
            senses,
            first.candidate,
            0,
        ),
        AutoSplitReviewCase(
            second.case_id,
            second.term,
            second.selected_sense_id,
            senses,
            second.candidate,
            0,
        ),
        AutoSplitReviewCase(
            "case-c",
            first.term,
            third_sense.sense_id,
            senses,
            first.candidate,
            0,
        ),
    )


def _critic_response(selected_sense_id: str) -> dict[str, object]:
    return {
        "confirmed": True,
        "selected_sense_id": selected_sense_id,
        "example_quality_confirmed": True,
        "identity_alignment_confirmed": True,
    }


def _critic_wire_response(
    case_index: int,
    sense_index: int,
    **overrides: object,
) -> dict[str, object]:
    response: dict[str, object] = {
        "c": case_index,
        "s": sense_index,
        "v": True,
        "q": True,
        "i": True,
    }
    response.update(overrides)
    return response


class AutoSplitSemanticCriticContractTests(unittest.TestCase):
    def test_prompt_and_strict_result_are_content_owned(self) -> None:
        cases = _cases()
        reviewers = (
            _reviewer(),
            AutoSplitReviewerDecision(
                True,
                "sibling",
                True,
                True,
                True,
                True,
                True,
                True,
                True,
            ),
        )
        prompt = build_semantic_critic_batch_prompt(cases, reviewers)
        batch = parse_semantic_critic_batch_response(
            {
                "d": [
                    _critic_wire_response(0, 0),
                    _critic_wire_response(1, 1),
                ]
            },
            review_cases=cases,
        )
        decision = parse_semantic_critic_response(
            _critic_response("sense"),
            expected_sense_ids=frozenset({"sense"}),
        )

        self.assertIn('"case_index":0', prompt)
        self.assertIn('"selected_sense_index":1', prompt)
        self.assertNotIn("translation", prompt)
        self.assertFalse(SEMANTIC_CRITIC_JSON_SCHEMA["additionalProperties"])
        schema = semantic_critic_batch_response_json_schema(cases)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["d"])
        self.assertEqual(
            set(schema["properties"]["d"]["items"]["required"]),
            {"c", "s", "v", "q", "i"},
        )
        self.assertEqual(len(batch), 2)
        self.assertTrue(decision.confirmed)

    def test_batch_requires_exact_complete_case_order_and_reviewer_count(self) -> None:
        cases = _cases()
        valid = [
            _critic_wire_response(0, 0),
            _critic_wire_response(1, 1),
        ]
        for decisions in (
            list(reversed(valid)),
            valid[:1],
            [valid[0], valid[0]],
            [{**valid[0], "c": 2}, valid[1]],
            [{**valid[0], "s": 1}, valid[1]],
            [{**valid[0], "c": False}, valid[1]],
            [{**valid[0], "extra": True}, valid[1]],
            [{key: value for key, value in valid[0].items() if key != "q"}, valid[1]],
            [{**valid[0], "q": 1}, valid[1]],
        ):
            with self.subTest(decisions=decisions), self.assertRaises(ValueError):
                parse_semantic_critic_batch_response(
                    {"d": decisions},
                    review_cases=cases,
                )
        with self.assertRaises(ValueError):
            build_semantic_critic_batch_prompt(cases, (_reviewer(),))

    def test_three_case_batch_rejects_a_valid_sibling_sense_identity(self) -> None:
        cases = _three_cases()
        decisions = [_critic_wire_response(index, index) for index in range(len(cases))]
        decisions[0]["s"] = 1

        with self.assertRaisesRegex(ValueError, "case or sense identities"):
            parse_semantic_critic_batch_response(
                {"d": decisions},
                review_cases=cases,
            )

    def test_batch_prompt_has_a_deterministic_context_bound(self) -> None:
        cases = _cases()
        senses = (
            AutoSplitSenseInput("sense", "noun", "a" * 4_000),
            AutoSplitSenseInput("sibling", "verb", "b" * 4_000),
        )
        oversized = tuple(
            AutoSplitReviewCase(
                value.case_id,
                value.term,
                value.selected_sense_id,
                senses,
                value.candidate,
                value.candidate_rank,
            )
            for value in cases
        )
        reviewers = (
            _reviewer(),
            AutoSplitReviewerDecision(
                True,
                "sibling",
                True,
                True,
                True,
                True,
                True,
                True,
                True,
            ),
        )

        with self.assertRaisesRegex(ValueError, "deterministic bound"):
            build_semantic_critic_batch_prompt(oversized, reviewers)

    def test_unknown_field_and_non_boolean_fail_closed(self) -> None:
        with self.assertRaises(ValueError):
            parse_semantic_critic_response(
                {
                    "confirmed": 1,
                    "selected_sense_id": "sense",
                    "example_quality_confirmed": True,
                    "identity_alignment_confirmed": True,
                },
                expected_sense_ids=frozenset({"sense"}),
            )

    def test_gate_evaluator_distinguishes_quality_veto(self) -> None:
        decision = parse_semantic_critic_response(
            {
                "confirmed": True,
                "selected_sense_id": "sense",
                "example_quality_confirmed": False,
                "identity_alignment_confirmed": True,
            },
            expected_sense_ids=frozenset({"sense"}),
        )

        self.assertEqual(
            evaluate_semantic_critic_decision(
                decision,
                expected_sense_id="sense",
                confirmation_gate=(
                    AutoSplitGateCode.SEMANTIC_CRITIC_FIRST_CONFIRMATION_PASSED
                ),
            ),
            ((), AutoSplitReasonCode.SEMANTIC_CRITIC_EXAMPLE_QUALITY_VETO),
        )


if __name__ == "__main__":
    unittest.main()
