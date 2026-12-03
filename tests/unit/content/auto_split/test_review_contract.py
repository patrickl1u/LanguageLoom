from __future__ import annotations

from dataclasses import replace
import json
import unittest

from anki_builder_app.content.auto_split.eligibility import (
    request_eligibility_reason,
)
from anki_builder_app.content.auto_split.identity import sense_identity
from anki_builder_app.content.auto_split.models import (
    AutoSplitCorpusCandidate,
    AutoSplitGateCode,
    AutoSplitReasonCode,
    AutoSplitReviewCase,
    AutoSplitReviewerDecision,
    AutoSplitRequest,
    AutoSplitSenseInput,
)
from anki_builder_app.content.auto_split.metamorphic_policy import (
    target_absent_case,
    transformed_review_cases,
)
from anki_builder_app.content.auto_split.policy_release import (
    INITIAL_AUTO_SPLIT_POLICY_RELEASE,
)
from anki_builder_app.content.auto_split.review_contract import (
    MAX_REVIEW_PROMPT_CHARACTERS,
    REVIEW_RESPONSE_JSON_SCHEMA,
    build_review_batch_prompt,
    evaluate_reviewer_decision,
    parse_review_batch_response,
    parse_review_response,
    review_batch_response_json_schema,
)
from anki_builder_app.content.auto_split.semantic_critic_contract import (
    MAX_SEMANTIC_CRITIC_PROMPT_CHARACTERS,
    build_semantic_critic_batch_prompt,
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


def _response() -> dict[str, object]:
    return {
        "accepted": True,
        "selected_sense_id": "sense",
        "independent_lexeme": True,
        "part_of_speech_match": True,
        "complete_clause": True,
        "context_independent": True,
        "natural_enough": True,
        "generalizable": True,
        "learner_useful": True,
    }


def _wire_response(
    case_index: int,
    sense_index: int,
    **overrides: object,
) -> dict[str, object]:
    response: dict[str, object] = {
        "c": case_index,
        "s": sense_index,
        "a": True,
        "i": True,
        "p": True,
        "q": True,
        "x": True,
        "n": True,
        "g": True,
        "l": True,
    }
    response.update(overrides)
    return response


def _cases() -> tuple[AutoSplitReviewCase, ...]:
    first = _case()
    sibling = AutoSplitSenseInput("sibling", "verb", "to word")
    senses = (*first.senses, sibling)
    return (
        AutoSplitReviewCase(
            "case-a",
            first.term,
            "sense",
            senses,
            first.candidate,
            0,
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
            first.candidate_rank,
        ),
        AutoSplitReviewCase(
            second.case_id,
            second.term,
            second.selected_sense_id,
            senses,
            second.candidate,
            second.candidate_rank,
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


class AutoSplitReviewContractTests(unittest.TestCase):
    def test_prompt_is_stable_data_and_strict_response_parses(self) -> None:
        cases = _cases()
        prompt = build_review_batch_prompt(cases)
        decisions = parse_review_batch_response(
            {
                "d": [
                    _wire_response(0, 0),
                    _wire_response(1, 1),
                ]
            },
            review_cases=cases,
        )
        decision = parse_review_response(
            json.dumps(_response()), expected_sense_ids=frozenset({"sense"})
        )

        self.assertIn('"case_index":0', prompt)
        self.assertIn('"selected_sense_index":1', prompt)
        self.assertNotIn("translation", prompt)
        self.assertFalse(REVIEW_RESPONSE_JSON_SCHEMA["additionalProperties"])
        schema = review_batch_response_json_schema(cases)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["d"])
        item_schema = schema["properties"]["d"]["items"]
        self.assertEqual(
            set(item_schema["required"]),
            {"c", "s", "a", "i", "p", "q", "x", "n", "g", "l"},
        )
        self.assertNotIn("case-a", json.dumps(schema, sort_keys=True))
        self.assertEqual(len(decisions), 2)
        self.assertEqual(decisions[1].selected_sense_id, "sibling")
        self.assertTrue(decision.accepted)

    def test_batch_requires_exact_complete_case_order_and_fields(self) -> None:
        cases = _cases()
        valid = [
            _wire_response(0, 0),
            _wire_response(1, 1),
        ]
        invalid_batches = (
            list(reversed(valid)),
            valid[:1],
            [valid[0], valid[0]],
            [{**valid[0], "c": 2}, valid[1]],
            [{**valid[0], "s": 1}, valid[1]],
            [{**valid[0], "c": False}, valid[1]],
            [{**valid[0], "extra": True}, valid[1]],
            [{key: value for key, value in valid[0].items() if key != "l"}, valid[1]],
            [{**valid[0], "a": 1}, valid[1]],
        )

        for decisions in invalid_batches:
            with self.subTest(decisions=decisions), self.assertRaises(ValueError):
                parse_review_batch_response(
                    {"d": decisions},
                    review_cases=cases,
                )

    def test_three_case_batch_rejects_a_valid_sibling_sense_identity(self) -> None:
        cases = _three_cases()
        decisions = [_wire_response(index, index) for index in range(len(cases))]
        decisions[0]["s"] = 1

        with self.assertRaisesRegex(ValueError, "case or sense identities"):
            parse_review_batch_response(
                {"d": decisions},
                review_cases=cases,
            )

    def test_batch_rejects_duplicate_or_mixed_family_inputs(self) -> None:
        cases = _cases()
        for invalid in (
            (),
            (cases[0], cases[0]),
            (
                cases[0],
                replace(cases[0], case_id="case-a-duplicate-rank"),
            ),
            (
                cases[0],
                AutoSplitReviewCase(
                    "case-b",
                    "different",
                    cases[1].selected_sense_id,
                    cases[1].senses,
                    cases[1].candidate,
                    cases[1].candidate_rank,
                ),
            ),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                build_review_batch_prompt(invalid)

    def test_batch_accepts_an_ordinary_four_case_family(self) -> None:
        cases = _cases()
        senses = (
            *cases[0].senses,
            AutoSplitSenseInput("sense-c", "noun", "third noun meaning"),
            AutoSplitSenseInput("sense-d", "verb", "third verb meaning"),
        )
        selected_ids = ("sense", "sibling", "sense-c", "sense-d")
        family = tuple(
            AutoSplitReviewCase(
                f"case-{index}",
                cases[0].term,
                selected_sense_id,
                senses,
                cases[index % 2].candidate,
                0,
            )
            for index, selected_sense_id in enumerate(selected_ids)
        )

        self.assertIn('"case_index":3', build_review_batch_prompt(family))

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

        with self.assertRaisesRegex(ValueError, "deterministic bound"):
            build_review_batch_prompt(oversized)

    def test_maximum_attested_family_fits_every_prompt_bound(self) -> None:
        release = INITIAL_AUTO_SPLIT_POLICY_RELEASE
        term = '"' * 64
        senses = tuple(
            AutoSplitSenseInput(
                sense_identity(
                    term=term,
                    part_of_speech='"' * 50,
                    definition='"' * 79 + f"{index:02}",
                    pronunciation='"' * 128,
                ),
                '"' * 50,
                '"' * 79 + f"{index:02}",
                '"' * 128,
                index,
            )
            for index in range(release.maximum_reviewed_senses)
        )
        request = AutoSplitRequest(
            term,
            "chinese",
            "template",
            senses,
        )
        sentence = term + "\u53e5" * 371 + "\u3002"
        cases = tuple(
            AutoSplitReviewCase(
                f"{sense.sense_id}:candidate:{candidate_index + 1}",
                term,
                sense.sense_id,
                senses,
                AutoSplitCorpusCandidate(
                    sentence,
                    '"' * 500,
                    "general",
                    "General",
                    f"ref-{sense_index}-{candidate_index}",
                    "corpus",
                    "General",
                    term,
                ),
                candidate_index,
            )
            for sense_index, sense in enumerate(senses)
            for candidate_index in range(
                release.maximum_review_candidates_per_sense
            )
        )
        reviewers = tuple(
            AutoSplitReviewerDecision(
                True,
                case.selected_sense_id,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
            )
            for case in cases
        )
        transformed = tuple(
            transformed_review_cases(case, seed=release.metamorphic_seed)
            for case in cases
        )
        reviewer_families = (
            cases,
            tuple(target_absent_case(case) for case in cases),
            *(
                tuple(case_transforms[index][1] for case_transforms in transformed)
                for index in range(4)
            ),
        )

        self.assertIsNone(request_eligibility_reason(request, release))
        for family in reviewer_families:
            self.assertLessEqual(
                len(build_review_batch_prompt(family)),
                MAX_REVIEW_PROMPT_CHARACTERS,
            )
        self.assertLessEqual(
            len(build_semantic_critic_batch_prompt(cases, reviewers)),
            MAX_SEMANTIC_CRITIC_PROMPT_CHARACTERS,
        )

    def test_unknown_missing_or_wrongly_typed_fields_fail_closed(self) -> None:
        for response in (
            {**_response(), "extra": True},
            {key: value for key, value in _response().items() if key != "learner_useful"},
            {**_response(), "accepted": 1},
            {**_response(), "selected_sense_id": "unknown"},
        ):
            with self.subTest(response=response):
                with self.assertRaises(ValueError):
                    parse_review_response(response, expected_sense_ids=frozenset({"sense"}))

    def test_gate_evaluator_accepts_only_complete_expected_identity(self) -> None:
        accepted = parse_review_response(
            _response(), expected_sense_ids=frozenset({"sense"})
        )
        gates, reason = evaluate_reviewer_decision(
            accepted,
            expected_sense_id="sense",
            identity_gate=AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,
        )
        self.assertEqual(gates, (AutoSplitGateCode.REVIEWER_B_IDENTITY_PASSED,))
        self.assertIsNone(reason)

        rejected = parse_review_response(
            {**_response(), "learner_useful": False},
            expected_sense_ids=frozenset({"sense"}),
        )
        self.assertEqual(
            evaluate_reviewer_decision(
                rejected,
                expected_sense_id="sense",
                identity_gate=AutoSplitGateCode.REVIEWER_A_IDENTITY_PASSED,
            ),
            ((), AutoSplitReasonCode.SEMANTIC_REVIEWER_VETO),
        )


if __name__ == "__main__":
    unittest.main()
