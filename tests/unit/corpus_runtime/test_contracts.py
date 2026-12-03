"""Tests for versioned corpus-service wire contracts."""

from __future__ import annotations

import unittest

from pydantic import ValidationError

from anki_builder_app.corpus_runtime.contracts import (
    ExampleLookupRequest,
    ExampleLookupResponse,
    ExampleLookupV2Request,
    ExampleLookupV2Response,
    FrequencyLookupRequest,
)


class CorpusRuntimeContractTests(unittest.TestCase):
    def test_beginner_policy_cannot_disable_pos_validation_or_impose_source_quotas(self):
        standard = ExampleLookupV2Request(terms=["喝水"], pos="Verb")
        self.assertNotIn("selection_policy", standard.model_dump())
        self.assertNotIn("preserve_script_distinctions", standard.model_dump())
        with self.assertRaises(ValidationError):
            ExampleLookupV2Request(terms=["丑"], pos="Character", preserve_script_distinctions=True)
        for changes in ({"validation_mode": "caller_owned"}, {"max_results_per_source": 2},
                        {"selection_policy": "unknown"}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                ExampleLookupV2Request.model_validate({"terms": ["喝水"], "pos": "Verb",
                    "selection_policy": "chinese_beginner_v1", **changes})

    def test_frequency_budget_is_optional_finite_and_bounded(self) -> None:
        self.assertEqual(FrequencyLookupRequest(terms=["term"]).model_dump(), {"terms": ["term"]})
        self.assertEqual(FrequencyLookupRequest(terms=["term"], timeout_seconds=0.25).timeout_seconds, 0.25)
        for value in (0, -1, 61, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                FrequencyLookupRequest(terms=["term"], timeout_seconds=value)

    def test_v1_lookup_contract_rejects_v2_only_fields(self) -> None:
        baseline = {
            "terms": ["term"],
            "pos": "Noun",
            "enabled_source_ids": ["general"],
            "max_results": 3,
            "timeout_seconds": 10,
            "log_prefix": "test",
            "log_missing_indexes": True,
        }

        request = ExampleLookupRequest.model_validate(baseline)

        self.assertEqual(request.model_dump(mode="json"), baseline)
        for field, value in (
            ("validation_mode", "caller_owned"),
            ("max_results_per_source", 25),
        ):
            with (
                self.subTest(field=field),
                self.assertRaises(ValidationError),
            ):
                ExampleLookupRequest.model_validate({**baseline, field: value})

    def test_v1_response_remains_release_identity_free(self) -> None:
        response = ExampleLookupResponse(candidates=[], source_reports=[])

        self.assertEqual(
            response.model_dump(mode="json"),
            {"candidates": [], "source_reports": []},
        )
        with self.assertRaises(ValidationError):
            ExampleLookupResponse.model_validate(
                {"candidates": [], "source_reports": [], "release_id": "a" * 64}
            )

    def test_v2_lookup_contract_accepts_only_known_modes_and_bounded_caps(self) -> None:
        request = ExampleLookupV2Request(
            terms=["term"],
            pos="Noun",
            validation_mode="caller_owned",
            max_results_per_source=25,
        )

        self.assertEqual(request.validation_mode, "caller_owned")
        self.assertEqual(request.max_results_per_source, 25)
        for values in (
            {"validation_mode": "unknown"},
            {"max_results_per_source": 0},
            {"max_results_per_source": 101},
            {"unexpected": True},
        ):
            with (
                self.subTest(values=values),
                self.assertRaises(ValidationError),
            ):
                ExampleLookupV2Request.model_validate(
                    {"terms": ["term"], "pos": "Noun", **values}
                )

    def test_v2_response_requires_a_manifest_sha_release_identity(self) -> None:
        response = ExampleLookupV2Response(
            candidates=[],
            source_reports=[],
            release_id="a" * 64,
        )

        self.assertEqual(response.release_id, "a" * 64)
        for release_id in ("", "not-a-sha", "g" * 64):
            with (
                self.subTest(release_id=release_id),
                self.assertRaises(ValidationError),
            ):
                ExampleLookupV2Response(
                    candidates=[],
                    source_reports=[],
                    release_id=release_id,
                )


if __name__ == "__main__":
    unittest.main()
