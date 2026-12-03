"""Tests for shared corpus HTTP adapters."""

from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch

from anki_builder_app.content.corpora.example_retrieval import CorpusExampleQuery
from anki_builder_app.corpus_runtime.client import CorpusServiceClient
from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.calls import resolve_external_call_timeout
from anki_builder_app.external.http import ExternalHttpResponse
from anki_builder_app.practice.domain.models import PracticeCard


class CorpusServiceClientTests(unittest.TestCase):
    def test_beginner_retains_partial_response_after_server_exhausts_work_budget(self):
        http = BudgetedLookupHttpClient()
        client = _client(http)
        query = CorpusExampleQuery(
            ("学习",), "Verb", max_results=100, deadline_monotonic=110.0,
            selection_policy="chinese_beginner_v1",
        )
        with patch("time.monotonic", side_effect=lambda: http.now):
            result = client.lookup(query)

        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].text, "我每天学习中文。")
        self.assertEqual(result.candidates[0].ref, "general:1")
        self.assertEqual(result.release_id, "b" * 64)
        self.assertTrue(result.source_reports[0].timed_out)
        self.assertFalse(result.source_reports[0].skipped)
        self.assertEqual(result.source_reports[0].accepted_candidates, 1)
        self.assertEqual(len(http.requests), 1)
        self.assertAlmostEqual(http.now, 109.04)
        self.assertEqual(http.requests[0].deadline_monotonic, 110.0)
        self.assertEqual(http.requests[0].timeout_seconds, 10.0)

    def test_beginner_work_budget_reserves_response_time_within_transport_limits(self):
        for timeout, deadline, expected in (
            (15.0, 110.0, 9.0),
            (2.0, 110.0, 1.8),
            (15.0, 100.5, 0.45),
            (15.0, 100.0001, 0.00009),
            (15.0, 0.0, 14.0),
            (120.0, 0.0, 60.0),
        ):
            with self.subTest(timeout=timeout, deadline=deadline):
                http = FakeHttpClient({
                    "candidates": [], "source_reports": [], "release_id": "b" * 64,
                })
                client = CorpusServiceClient(
                    base_url="http://corpus.example", auth_token="t" * 32,
                    timeout_seconds=timeout, http_client=http,
                )
                with patch("time.monotonic", return_value=100.0):
                    result = client.lookup(CorpusExampleQuery(
                        ("学习",), "Verb", deadline_monotonic=deadline,
                        selection_policy="chinese_beginner_v1",
                    ))
                self.assertEqual(result.release_id, "b" * 64)
                self.assertEqual(len(http.requests), 1)
                request = http.requests[0]
                self.assertAlmostEqual(request.json_body["timeout_seconds"], expected)
                self.assertEqual(request.timeout_seconds, timeout)
                self.assertEqual(request.deadline_monotonic, deadline or None)

    def test_beginner_expiry_during_request_preparation_skips_transport(self):
        for times in ((110.0,), (109.999, 110.001)):
            with self.subTest(times=times):
                http = FakeHttpClient({})
                with patch("time.monotonic", side_effect=times):
                    result = _client(http).lookup(CorpusExampleQuery(
                        ("学习",), "Verb", deadline_monotonic=110.0,
                        selection_policy="chinese_beginner_v1",
                    ))
                self.assertEqual(http.requests, [])
                self.assertEqual(result.candidates, ())
                self.assertTrue(all(r.timed_out and r.skipped for r in result.source_reports))

    def test_beginner_real_transport_timeout_reports_elapsed_request_time_without_retry(self):
        http = BudgetedLookupHttpClient(response_overhead=2.0)
        with (
            patch("time.monotonic", side_effect=lambda: http.now),
            patch("time.perf_counter", side_effect=lambda: http.now),
        ):
            result = _client(http).lookup(CorpusExampleQuery(
                ("学习",), "Verb", deadline_monotonic=110.0,
                enabled_source_ids=frozenset({"general"}),
                selection_policy="chinese_beginner_v1",
            ))
        self.assertEqual(result.candidates, ())
        self.assertEqual(len(http.requests), 1)
        self.assertEqual(len(result.source_reports), 1)
        report = result.source_reports[0]
        self.assertEqual(report.status, "timeout")
        self.assertTrue(report.skipped)
        self.assertEqual(report.accepted_candidates, 0)
        self.assertEqual(report.elapsed_ms, 10000)
        self.assertEqual(report.provider_operation, "example_lookup_v2")
        self.assertIsNone(report.http_status)

    def test_beginner_miss_and_invalid_response_remain_distinct_without_retry(self):
        for payload, failure in (({
            "candidates": [], "source_reports": [], "release_id": "b" * 64,
        }, False), ({"unexpected": []}, True)):
            with self.subTest(failure=failure):
                http = FakeHttpClient(payload)
                result = _client(http).lookup(CorpusExampleQuery(
                    ("学习",), "Verb", selection_policy="chinese_beginner_v1",
                ))
                self.assertEqual(result.candidates, ())
                self.assertEqual(len(http.requests), 1)
                self.assertEqual(bool(result.source_reports), failure)
                if failure:
                    self.assertEqual(result.source_reports[0].status, "service_unavailable")
                    self.assertIn("invalid", result.source_reports[0].error)

    def test_standard_and_caller_owned_budgets_and_payloads_are_unchanged(self):
        for validation, cap in (("standard", None), ("caller_owned", None), ("standard", 25)):
            for deadline in (0.0, 110.0):
                with self.subTest(validation=validation, cap=cap, deadline=deadline):
                    http = FakeHttpClient({
                        "candidates": [], "source_reports": [], "release_id": "b" * 64,
                    } if validation == "caller_owned" or cap else {
                        "candidates": [], "source_reports": [],
                    })
                    with patch("time.monotonic", return_value=100.0):
                        _client(http).lookup(CorpusExampleQuery(
                            ("学习",), "Verb", deadline_monotonic=deadline,
                            validation_mode=validation, max_results_per_source=cap,
                        ))
                    request = http.requests[0]
                    self.assertNotIn("selection_policy", request.json_body)
                    self.assertNotIn("preserve_script_distinctions", request.json_body)
                    self.assertEqual(request.json_body["timeout_seconds"], 10.0 if deadline else None)
                    self.assertEqual(request.deadline_monotonic, deadline or None)

    def test_beginner_policy_reaches_v2_and_preserves_release_identity(self):
        http = FakeHttpClient({"candidates": [], "source_reports": [], "release_id": "b" * 64})
        result = _client(http).lookup(CorpusExampleQuery(("喝水",), "Verb", max_results=100,
            selection_policy="chinese_beginner_v1", preserve_script_distinctions=True))
        self.assertTrue(http.requests[0].json_body["preserve_script_distinctions"])
        self.assertEqual(http.requests[0].url, "http://corpus.example/v2/examples/lookup")
        self.assertEqual(http.requests[0].json_body["selection_policy"], "chinese_beginner_v1")
        self.assertEqual(result.release_id, "b" * 64)

    def test_old_server_rejecting_beginner_policy_is_not_retried_as_standard(self):
        http = FakeHttpClient(error=ExternalCallError(provider_id="corpus_service", operation="example_lookup_v2",
            kind=ExternalCallFailureKind.REJECTED, message="unsupported policy", retryable=False, status_code=422))
        result = _client(http).lookup(CorpusExampleQuery(("喝水",), "Verb", selection_policy="chinese_beginner_v1"))
        self.assertEqual(result.candidates, ())
        self.assertTrue(result.source_reports)
        self.assertEqual(len(http.requests), 1)

    def test_frequency_deadline_reaches_transport_and_expired_calls_are_skipped(self) -> None:
        http = FakeHttpClient({"counts": {"詞": 3}, "unavailable_reason": ""})
        client = _client(http)
        with patch("anki_builder_app.corpus_runtime.client.time.monotonic", return_value=100.0):
            self.assertEqual(client.frequencies(("詞",), deadline_monotonic=101.0).counts, {"詞": 3})
            expired = client.frequencies(("詞",), deadline_monotonic=100.0)
        self.assertEqual(len(http.requests), 1)
        self.assertEqual(http.requests[0].deadline_monotonic, 101.0)
        self.assertEqual(http.requests[0].json_body, {"terms": ["詞"], "timeout_seconds": 1.0})
        self.assertEqual(expired.counts, {})
        self.assertIn("deadline", expired.unavailable_reason)

    def test_frequency_without_deadline_keeps_legacy_wire_shape(self) -> None:
        http = FakeHttpClient({"counts": {"term": 3}})
        self.assertEqual(_client(http).frequencies(("term",)).counts, {"term": 3})
        self.assertEqual(http.requests[0].json_body, {"terms": ["term"]})

    def test_old_server_rejection_does_not_retry_without_deadline(self) -> None:
        http = FakeHttpClient(error=ExternalCallError(
            provider_id="corpus_service", operation="frequency_lookup",
            kind=ExternalCallFailureKind.REJECTED, message="unknown timeout field",
            retryable=False, status_code=422,
        ))
        result = _client(http).frequencies(("term",), deadline_monotonic=time.monotonic() + 1)
        self.assertEqual(result.counts, {})
        self.assertTrue(result.unavailable_reason)
        self.assertEqual(len(http.requests), 1)
        self.assertIn("timeout_seconds", http.requests[0].json_body)

    def test_readability_survives_frequency_transport_timeout_without_retry(self) -> None:
        from anki_builder_app.content.examples.readability import ChineseReadabilityRanker

        http = FakeHttpClient(error=TimeoutError("deadline exceeded"))
        with patch("time.monotonic", return_value=100.0):
            result = ChineseReadabilityRanker(_client(http)).rank(
                ("我每天早上都會坐在餐桌旁邊慢慢喝粥。", "我每天都喝粥。"),
                target_forms=("粥",), deadline_monotonic=100.5,
            )
        self.assertEqual(result[0].sentence, "我每天都喝粥。")
        self.assertEqual(len(http.requests), 1)
        self.assertEqual(http.requests[0].deadline_monotonic, 100.5)

    def test_constructor_rejects_missing_url_and_non_positive_timeout(self) -> None:
        with self.assertRaisesRegex(ValueError, "base URL"):
            CorpusServiceClient(
                base_url="",
                auth_token="t" * 32,
                timeout_seconds=1,
                http_client=FakeHttpClient({}),
            )
        with self.assertRaisesRegex(ValueError, "timeout"):
            CorpusServiceClient(
                base_url="http://corpus",
                auth_token="t" * 32,
                timeout_seconds=0,
                http_client=FakeHttpClient({}),
            )

    def test_lookup_serializes_deadline_and_restores_domain_result(self) -> None:
        http = FakeHttpClient(
            {
                "candidates": [
                    {
                        "text": "sentence",
                        "translation": "translation",
                        "source": "general",
                        "source_id": "general",
                        "lookup_term": "term",
                        "example_source": "corpus",
                        "example_flag": "general",
                        "source_type": "sqlite_index",
                        "latency_class": "sync",
                        "requires_review_before_auto_apply": False,
                        "ref": "test:1",
                        "score": 10.0,
                    }
                ],
                "source_reports": [],
            }
        )
        client = _client(http)

        result = client.lookup(
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                enabled_source_ids=frozenset({"general"}),
                max_results=3,
                deadline_monotonic=time.monotonic() + 5,
            )
        )

        self.assertEqual(result.candidates[0].text, "sentence")
        self.assertEqual(result.release_id, "")
        request = http.requests[0]
        self.assertEqual(request.url, "http://corpus.example/v1/examples/lookup")
        self.assertEqual(request.headers["Authorization"], f"Bearer {'t' * 32}")
        self.assertEqual(request.json_body["terms"], ["term"])
        self.assertEqual(request.json_body["enabled_source_ids"], ["general"])
        self.assertGreater(request.json_body["timeout_seconds"], 0)
        self.assertLessEqual(request.json_body["timeout_seconds"], 5)

    def test_lookup_selects_v2_for_caller_owned_validation_and_source_caps(self) -> None:
        queries = (
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                validation_mode="caller_owned",
            ),
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                max_results_per_source=25,
            ),
        )
        for query in queries:
            with self.subTest(query=query):
                http = FakeHttpClient(
                    {
                        "candidates": [],
                        "source_reports": [],
                        "release_id": "b" * 64,
                    }
                )
                result = _client(http).lookup(query)

                request = http.requests[0]
                self.assertEqual(
                    request.url,
                    "http://corpus.example/v2/examples/lookup",
                )
                self.assertEqual(request.operation, "example_lookup_v2")
                self.assertEqual(
                    request.json_body["validation_mode"],
                    query.validation_mode,
                )
                self.assertEqual(
                    request.json_body["max_results_per_source"],
                    query.max_results_per_source,
                )
                self.assertEqual(result.release_id, "b" * 64)

    def test_release_preflight_and_lookup_result_identities_remain_distinct(self) -> None:
        http = FakeHttpClient(
            responses=[
                {
                    "status": "ready",
                    "active_requests": 0,
                    "pending_requests": 0,
                    "credential_overlap_supported": True,
                    "release": {
                        "available": True,
                        "release_id": "a" * 64,
                        "created_at": "",
                        "total_bytes": 0,
                        "files": [],
                        "error": "",
                    },
                },
                {
                    "candidates": [],
                    "source_reports": [],
                    "release_id": "b" * 64,
                },
            ]
        )
        client = _client(http)
        deadline = time.monotonic() + 5

        preflight_release_id = client.current_release_id(
            deadline_monotonic=deadline
        )
        result = client.lookup(
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                validation_mode="caller_owned",
                deadline_monotonic=deadline,
            )
        )

        self.assertEqual(preflight_release_id, "a" * 64)
        self.assertEqual(result.release_id, "b" * 64)
        self.assertEqual(http.requests[0].method, "GET")
        self.assertEqual(http.requests[0].url, "http://corpus.example/ready")
        self.assertIsNone(http.requests[0].json_body)

    def test_release_preflight_rejects_expired_deadline_without_transport(self) -> None:
        http = FakeHttpClient({})
        client = _client(http)

        with self.assertRaisesRegex(TimeoutError, "identity deadline"):
            client.current_release_id(deadline_monotonic=time.monotonic() - 1)

        self.assertEqual(http.requests, [])

    def test_lookup_degrades_typed_transport_failure_into_source_reports(self) -> None:
        error = ExternalCallError(
            provider_id="corpus_service",
            operation="example_lookup",
            kind=ExternalCallFailureKind.UNAVAILABLE,
            message="service unavailable",
            retryable=True,
            status_code=503,
        )
        client = _client(FakeHttpClient(error=error))

        result = client.lookup(
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                enabled_source_ids=frozenset({"general"}),
            )
        )

        self.assertEqual(result.candidates, ())
        self.assertEqual(len(result.source_reports), 1)
        self.assertEqual(result.source_reports[0].failure_kind, "unavailable")
        self.assertTrue(result.source_reports[0].retryable)
        self.assertEqual(result.source_reports[0].http_status, 503)

    def test_lookup_reports_gateway_deadline_as_timeout_instead_of_miss(self) -> None:
        error = ExternalCallError(
            provider_id="corpus_service",
            operation="example_lookup",
            kind=ExternalCallFailureKind.REJECTED,
            message="corpus example lookup deadline exceeded",
            retryable=True,
            status_code=504,
        )
        client = _client(FakeHttpClient(error=error))

        result = client.lookup(
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                enabled_source_ids=frozenset({"general"}),
            )
        )

        report = result.source_reports[0]
        self.assertEqual(report.status, "timeout")
        self.assertEqual(report.failure_kind, "timeout")
        self.assertTrue(report.timed_out)
        self.assertEqual(report.http_status, 504)

    def test_all_domain_adapters_use_the_same_authenticated_client(self) -> None:
        http = FakeHttpClient(
            responses=[
                {"counts": {"term": 12}, "unavailable_reason": ""},
                {"context": "one\ntwo"},
                {
                    "contexts": [
                        {
                            "source": "general",
                            "ref": "test:1",
                            "anchor": "one",
                            "passage": "one\ntwo",
                        }
                    ]
                },
                {
                    "evidence": [
                        {
                            "index": 1,
                            "lookup_term": "term",
                            "zh": "sentence",
                            "translation": "translation",
                            "source": "zhwiki",
                            "source_id": "zhwiki",
                            "ref": "wiki:1",
                            "score": 5.0,
                            "example_source": "corpus",
                            "example_flag": "zhwiki",
                        }
                    ]
                },
            ]
        )
        client = _client(http)
        card = _card()

        self.assertEqual(client.frequencies(("term",)).counts, {"term": 12})
        self.assertEqual(client.context_for_card(card), "one\ntwo")
        self.assertEqual(
            client.contexts_for_card(card),
            [("general", "test:1", "one", "one\ntwo")],
        )
        self.assertEqual(
            client.collect(("term",), limit=2, candidate_limit=50)[0].source_id,
            "zhwiki",
        )
        self.assertEqual(len(http.requests), 4)
        self.assertTrue(
            all(request.headers["Authorization"] for request in http.requests)
        )

    def test_active_policies_do_not_advertise_unpublished_opus_index(self) -> None:
        policies = _client(FakeHttpClient({})).source_policies()

        self.assertEqual(
            [policy.source_id for policy in policies],
            ["general", "literary", "zhwiki", "mnbvc", "wmt"],
        )
        self.assertTrue(all(policy.index_path is None for policy in policies))

    def test_expired_lookup_and_empty_frequency_do_not_call_transport(self) -> None:
        http = FakeHttpClient({})
        client = _client(http)

        lookup = client.lookup(
            CorpusExampleQuery(
                terms=("term",),
                pos="Noun",
                deadline_monotonic=time.monotonic() - 1,
            )
        )
        frequency = client.frequencies(("",))

        self.assertEqual(lookup.candidates, ())
        self.assertEqual(len(lookup.source_reports), 5)
        self.assertIn("deadline exceeded", lookup.source_reports[0].error)
        self.assertEqual(lookup.source_reports[0].status, "timeout")
        self.assertTrue(lookup.source_reports[0].timed_out)
        self.assertEqual(frequency.counts, {})
        self.assertEqual(http.requests, [])

    def test_optional_adapters_degrade_transport_and_invalid_payloads(self) -> None:
        failure = _client(FakeHttpClient(error=RuntimeError("offline")))
        card = _card()

        frequency = failure.frequencies(("term",))

        self.assertIn("offline", frequency.unavailable_reason)
        self.assertIsNone(failure.context_for_card(card))
        self.assertEqual(failure.contexts_for_card(card), [])

        invalid = _client(FakeHttpClient({"unexpected": []}))
        with self.assertRaisesRegex(ValueError, "invalid definition_evidence"):
            invalid.collect(("term",), limit=2, candidate_limit=50)


class FakeHttpClient:
    def __init__(
        self,
        response: dict[str, object] | None = None,
        *,
        responses: list[dict[str, object]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.responses = list(responses or [response or {}])
        self.error = error
        self.requests = []

    def execute(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        payload = self.responses.pop(0)
        return ExternalHttpResponse(
            status_code=200,
            body=json.dumps(payload).encode(),
            encoding="utf-8",
            headers=(),
        )


class BudgetedLookupHttpClient:
    """A server uses its work budget, then takes time to deliver partial results."""

    def __init__(self, *, response_overhead=0.04):
        self.now = 100.0
        self.response_overhead = response_overhead
        self.requests = []

    def execute(self, request):
        self.requests.append(request)
        timeout = resolve_external_call_timeout(
            request.timeout_seconds, provider_id=request.provider_id,
            operation=request.operation, deadline_monotonic=request.deadline_monotonic,
            monotonic=lambda: self.now,
        )
        duration = request.json_body["timeout_seconds"] + self.response_overhead
        self.now += min(duration, timeout)
        if duration >= timeout:
            raise ExternalCallError(
                provider_id=request.provider_id, operation=request.operation,
                kind=ExternalCallFailureKind.TIMEOUT, message="response timed out",
                retryable=True,
            )
        return ExternalHttpResponse(
            status_code=200, encoding="utf-8", headers=(),
            body=json.dumps({
                "candidates": [{
                    "text": "我每天学习中文。", "translation": "I study Chinese every day.",
                    "source": "UNPC", "source_id": "general", "lookup_term": "学习",
                    "example_source": "corpus", "example_flag": "UNPC",
                    "source_type": "sqlite_index", "latency_class": "sync",
                    "requires_review_before_auto_apply": False, "ref": "general:1", "score": 1.0,
                }],
                "source_reports": [{
                    "source_id": "general", "source_type": "sqlite_index", "latency_class": "sync",
                    "status": "timeout", "elapsed_ms": int(duration * 1000),
                    "accepted_candidates": 1, "timed_out": True, "skipped": False,
                }],
                "release_id": "b" * 64,
            }).encode(),
        )


def _client(http: FakeHttpClient) -> CorpusServiceClient:
    return CorpusServiceClient(
        base_url="http://corpus.example",
        auth_token="t" * 32,
        timeout_seconds=10.0,
        http_client=http,
    )


def _card() -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="note",
        traditional="term",
        simplified="term",
        pos="Noun",
        pinyin="term",
        definition_html="definition",
        definition_text="definition",
        example_html="sentence",
        example_text="sentence",
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()
