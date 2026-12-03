"""Tests for the authenticated corpus HTTP API."""

from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from anki_builder_app.configuration.runtime import load_app_config
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusSourceReport,
)
from anki_builder_app.content.definition_lookup import DefinitionEvidenceSentence
from anki_builder_app.corpus_runtime.app import (
    CORPUS_HANLP_PREWARM_PROBE,
    _authorize_bearer,
    create_app,
    create_service,
    main,
    prewarm_corpus_hanlp,
)
from anki_builder_app.corpus_runtime.contracts import (
    DefinitionEvidenceRequest,
    ExampleLookupRequest,
    ExampleLookupV2Request,
    FrequencyLookupRequest,
    PracticeCardPayload,
    ReadingContextRequest,
    ReadingContextsRequest,
)
from anki_builder_app.corpus_runtime.release import (
    CorpusReleaseSnapshot,
    CorpusReleaseUnavailableError,
)
from anki_builder_app.corpus_runtime.service import (
    CorpusServiceBusyError,
    CorpusServiceDeadlineExceededError,
)
from anki_builder_app.deck_content.positioning import FrequencyLookupResult


TOKEN = "a" * 32
PREVIOUS_TOKEN = "b" * 32


class CorpusRuntimeAppTests(unittest.TestCase):
    def test_beginner_endpoint_preserves_selection_policy_and_validation(self):
        service = FakeService()
        endpoint = _endpoint(create_app(service, auth_token=TOKEN), "/v2/examples/lookup")
        endpoint(ExampleLookupV2Request(terms=["喝水"], pos="Verb", max_results=100,
            selection_policy="chinese_beginner_v1", preserve_script_distinctions=True))
        self.assertEqual(service.lookup_query.selection_policy, "chinese_beginner_v1")
        self.assertEqual(service.lookup_query.validation_mode, "standard")
        self.assertEqual(service.lookup_query.max_results, 100)
        self.assertTrue(service.lookup_query.preserve_script_distinctions)

    def test_frequency_endpoint_converts_relative_budget_to_server_deadline(self) -> None:
        service = FakeService()
        endpoint = _endpoint(create_app(service, auth_token=TOKEN), "/v1/frequencies")
        with patch("anki_builder_app.corpus_runtime.app.time.monotonic", return_value=500.0):
            result = endpoint(FrequencyLookupRequest(terms=["term"], timeout_seconds=0.25))
        self.assertEqual(result.counts, {"term": 12})
        self.assertEqual(service.frequency_deadline, 500.25)
        endpoint(FrequencyLookupRequest(terms=["term"]))
        self.assertIsNone(service.frequency_deadline)

    def test_health_is_available_before_release_but_queries_require_auth(self) -> None:
        app = create_app(FakeService(), auth_token=TOKEN)

        health = _endpoint(app, "/health")()
        frequencies = _endpoint(app, "/v1/frequencies")(
            FrequencyLookupRequest(terms=["term"])
        )

        self.assertEqual(health.status, "ok")
        self.assertTrue(health.credential_overlap_supported)
        self.assertFalse(health.release.available)
        with self.assertRaises(HTTPException) as unavailable:
            _endpoint(app, "/ready")()
        self.assertEqual(unavailable.exception.status_code, 503)
        self.assertEqual(
            unavailable.exception.detail,
            "corpus release is not installed",
        )
        with self.assertRaises(HTTPException) as unauthenticated:
            _authorize_bearer(None, TOKEN)
        self.assertEqual(unauthenticated.exception.status_code, 401)
        _authorize_bearer(f"Bearer {TOKEN}", TOKEN)
        self.assertEqual(frequencies.counts, {"term": 12})

    def test_short_authentication_token_is_rejected_at_bootstrap(self) -> None:
        with self.assertRaisesRegex(ValueError, "at least 32"):
            create_app(FakeService(), auth_token="short")

        with self.assertRaisesRegex(ValueError, "PREVIOUS_TOKEN must be at least"):
            create_app(
                FakeService(),
                auth_token=TOKEN,
                previous_auth_token="short",
            )

    def test_rotation_window_accepts_current_and_previous_tokens(self) -> None:
        app = create_app(
            FakeService(release_available=True),
            auth_token=TOKEN,
            previous_auth_token=PREVIOUS_TOKEN,
        )
        authorize = _route(app, "/v1/frequencies").dependant.dependencies[0].call

        authorize(f"Bearer {TOKEN}")
        authorize(f"Bearer {PREVIOUS_TOKEN}")
        with self.assertRaises(HTTPException) as rejected:
            authorize(f"Bearer {'z' * 32}")
        self.assertEqual(rejected.exception.status_code, 401)

    def test_v1_and_v2_example_routes_apply_the_same_authentication(self) -> None:
        app = create_app(
            FakeService(release_available=True),
            auth_token=TOKEN,
            previous_auth_token=PREVIOUS_TOKEN,
        )

        for path in ("/v1/examples/lookup", "/v2/examples/lookup"):
            authorize = _route(app, path).dependant.dependencies[0].call
            with self.subTest(path=path):
                authorize(f"Bearer {TOKEN}")
                authorize(f"Bearer {PREVIOUS_TOKEN}")
                with self.assertRaises(HTTPException) as rejected:
                    authorize(f"Bearer {'z' * 32}")
                self.assertEqual(rejected.exception.status_code, 401)

    def test_rotation_rejects_reusing_the_current_token_as_previous(self) -> None:
        with self.assertRaisesRegex(ValueError, "must differ"):
            create_app(
                FakeService(),
                auth_token=TOKEN,
                previous_auth_token=TOKEN,
            )

    def test_auth_tokens_require_printable_non_whitespace_ascii(self) -> None:
        for keyword in ("auth_token", "previous_auth_token"):
            for invalid in (f" {TOKEN}", f"{TOKEN} ", "\u2603" * 32):
                arguments = {"auth_token": TOKEN, keyword: invalid}
                with (
                    self.subTest(keyword=keyword, invalid=invalid),
                    self.assertRaisesRegex(
                        ValueError,
                        "printable non-whitespace ASCII",
                    ),
                ):
                    create_app(FakeService(), **arguments)

    def test_all_routes_project_domain_results_and_registered_errors(self) -> None:
        service = FakeService(release_available=True)
        app = create_app(service, auth_token=TOKEN)
        card = _card_payload()

        _route(app, "/v1/examples/lookup").dependant.dependencies[0].call(
            f"Bearer {TOKEN}"
        )
        _route(app, "/v2/examples/lookup").dependant.dependencies[0].call(
            f"Bearer {TOKEN}"
        )
        lookup = _endpoint(app, "/v1/examples/lookup")(
            ExampleLookupRequest(
                terms=["term"],
                pos="Noun",
                enabled_source_ids=["general"],
                max_results=2,
                timeout_seconds=2,
                log_prefix="test",
                log_missing_indexes=True,
            )
        )
        lookup_v2 = _endpoint(app, "/v2/examples/lookup")(
            ExampleLookupV2Request(
                terms=["term"],
                pos="Noun",
                enabled_source_ids=["general"],
                timeout_seconds=2,
                validation_mode="caller_owned",
                max_results_per_source=25,
            )
        )
        frequencies = _endpoint(app, "/v1/frequencies")(
            FrequencyLookupRequest(terms=["term"])
        )
        context = _endpoint(app, "/v1/reading/context")(
            ReadingContextRequest(card=card)
        )
        contexts = _endpoint(app, "/v1/reading/contexts")(
            ReadingContextsRequest(card=card, limit=3)
        )
        evidence = _endpoint(app, "/v1/definitions/evidence")(
            DefinitionEvidenceRequest(
                terms=["term"],
                limit=2,
                candidate_limit=50,
            )
        )

        self.assertEqual(_endpoint(app, "/ready")().status, "ready")
        self.assertEqual(lookup.candidates[0].text, "term sentence")
        self.assertFalse(hasattr(lookup, "release_id"))
        self.assertEqual(lookup_v2.release_id, "a" * 64)
        self.assertEqual(lookup.source_reports[0].source_id, "general")
        self.assertEqual(frequencies.counts, {"term": 12})
        self.assertEqual(context.context, "one\ntwo")
        self.assertEqual(contexts.contexts[0].passage, "one\ntwo")
        self.assertEqual(evidence.evidence[0].source_id, "zhwiki")
        self.assertEqual(
            service.lookup_query.enabled_source_ids,
            frozenset({"general"}),
        )
        self.assertEqual(service.lookup_query.validation_mode, "caller_owned")
        self.assertEqual(service.lookup_query.max_results_per_source, 25)
        self.assertGreater(service.lookup_query.deadline_monotonic, time.monotonic())
        self.assertEqual(service.reading_limit, 3)

        busy = asyncio.run(
            app.exception_handlers[CorpusServiceBusyError](
                None,
                CorpusServiceBusyError("busy"),
            )
        )
        unavailable = asyncio.run(
            app.exception_handlers[CorpusReleaseUnavailableError](
                None,
                CorpusReleaseUnavailableError("missing"),
            )
        )
        deadline = asyncio.run(
            app.exception_handlers[CorpusServiceDeadlineExceededError](
                None,
                CorpusServiceDeadlineExceededError("deadline"),
            )
        )
        self.assertEqual(
            (busy.status_code, unavailable.status_code, deadline.status_code),
            (429, 503, 504),
        )

    def test_bootstrap_builds_service_and_default_application(self) -> None:
        config = load_app_config(
            values={
                "CORPUS_DATA_DIR": "/tmp/test-corpus-release",
                "CORPUS_SEARCH_CANDIDATE_LIMIT": "25",
                "CORPUS_SEARCH_QUERY_TIMEOUT_SECONDS": "3",
                "CORPUS_SEARCH_PARALLELISM": "2",
                "CORPUS_SEARCH_DEBUG": "true",
                "CORPUS_SERVICE_AUTH_TOKEN": TOKEN,
                "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN": PREVIOUS_TOKEN,
                "CORPUS_SERVICE_EXAMPLE_CANDIDATE_LIMIT": "75",
                "EXERCISES_READING_CONTEXT_BEFORE": "4",
                "EXERCISES_READING_CONTEXT_AFTER": "2",
            }
        )

        service = create_service(config)

        self.assertEqual(service.settings.search.candidate_limit, 25)
        self.assertEqual(service.settings.search.query_timeout_seconds, 3)
        self.assertEqual(service.settings.search.parallelism, 2)
        self.assertTrue(service.settings.search.debug)
        self.assertEqual(service.settings.candidate_limit, 75)
        self.assertEqual(service.settings.reading_before, 4)
        self.assertEqual(service.settings.reading_after, 2)
        with (
            patch(
                "anki_builder_app.corpus_runtime.app.load_app_config",
                return_value=config,
            ),
            patch(
                "anki_builder_app.corpus_runtime.app.create_service",
                return_value=FakeService(),
            ),
        ):
            configured = create_app()
        self.assertEqual(_endpoint(configured, "/health")().status, "ok")

    def test_runtime_entrypoint_binds_the_previous_rotation_token(self) -> None:
        config = load_app_config(
            values={
                "CORPUS_SERVICE_AUTH_TOKEN": TOKEN,
                "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN": PREVIOUS_TOKEN,
            }
        )
        service = FakeService()
        application = object()
        with (
            patch(
                "anki_builder_app.corpus_runtime.app.load_app_config",
                return_value=config,
            ),
            patch(
                "anki_builder_app.corpus_runtime.app.create_service",
                return_value=service,
            ),
            patch(
                "anki_builder_app.corpus_runtime.app.create_app",
                return_value=application,
            ) as create_application,
            patch(
                "anki_builder_app.corpus_runtime.app.prewarm_corpus_hanlp",
            ) as prewarm,
            patch("uvicorn.run") as run_server,
        ):
            main()

        prewarm.assert_called_once_with()
        create_application.assert_called_once_with(
            service,
            auth_token=TOKEN,
            previous_auth_token=PREVIOUS_TOKEN,
        )
        run_server.assert_called_once_with(
            application,
            host=config.corpus_service.bind_host,
            port=config.corpus_service.port,
            access_log=False,
            log_config=None,
        )

    def test_hanlp_prewarm_exercises_pos_pipeline_and_fails_closed(self) -> None:
        with patch(
            "anki_builder_app.corpus_runtime.app.pos_tag_sentence",
            return_value=[("\u6211", "PN"), ("\u94f6\u884c", "NN")],
        ) as tag:
            elapsed_ms = prewarm_corpus_hanlp()

        self.assertGreaterEqual(elapsed_ms, 0)
        tag.assert_called_once_with(CORPUS_HANLP_PREWARM_PROBE)

        with (
            patch(
                "anki_builder_app.corpus_runtime.app.pos_tag_sentence",
                return_value=[],
            ),
            self.assertRaisesRegex(RuntimeError, "startup probe"),
        ):
            prewarm_corpus_hanlp()


class FakeService:
    lookup_query = None
    reading_limit = 0

    def __init__(self, *, release_available: bool = False) -> None:
        self.release_available = release_available

    def health(self):
        return (
            0,
            0,
            CorpusReleaseSnapshot(
                available=self.release_available,
                files=("general_index.sqlite3",) if self.release_available else (),
                error=(
                    "" if self.release_available else "corpus release is not installed"
                ),
            ),
        )

    def frequencies(self, terms, *, deadline_monotonic=None):
        self.frequency_deadline = deadline_monotonic
        return FrequencyLookupResult(
            counts={term: 12 for term in terms},
        )

    def example_lookup(self, query):
        self.lookup_query = query
        return CorpusExampleLookupResult(
            candidates=(
                CorpusExampleCandidate(
                    text="term sentence",
                    translation="translation",
                    source="General",
                    source_id="general",
                    lookup_term="term",
                    example_source="corpus",
                    example_flag="general",
                    source_type="sqlite_index",
                    latency_class="sync",
                ),
            ),
            source_reports=(
                CorpusSourceReport(
                    source_id="general",
                    source_type="sqlite_index",
                    latency_class="sync",
                    status="ok",
                    elapsed_ms=1,
                ),
            ),
            release_id="a" * 64,
        )

    def reading_context(self, card):
        self.reading_card = card
        return "one\ntwo"

    def reading_contexts(self, card, *, limit):
        self.reading_card = card
        self.reading_limit = limit
        return [("general", "test:1", "one", "one\ntwo")]

    def definition_evidence(self, terms, *, limit, candidate_limit):
        self.evidence_call = (terms, limit, candidate_limit)
        return (
            DefinitionEvidenceSentence(
                index=1,
                lookup_term="term",
                zh="term sentence",
                translation="translation",
                source="zhwiki",
                source_id="zhwiki",
                ref="wiki:1",
                score=5.0,
                example_source="corpus",
                example_flag="zhwiki",
            ),
        )


def _card_payload() -> PracticeCardPayload:
    return PracticeCardPayload(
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
        alt_forms=["alternate"],
        fields={"Traditional": "term"},
    )


def _endpoint(app, path: str):
    return _route(app, path).endpoint


def _route(app, path: str):
    for route in app.routes:
        if getattr(route, "path", None) == path:
            return route
    raise AssertionError(f"missing route: {path}")


if __name__ == "__main__":
    unittest.main()
