"""Tests for shared corpus query ownership and bounded execution."""

from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupResult,
    CorpusExampleQuery,
)
from anki_builder_app.content.corpora.index import CorpusSearchSettings
from anki_builder_app.corpus_runtime.release import (
    CorpusReleaseActivation,
    CorpusReleaseSnapshot,
)
from anki_builder_app.corpus_runtime.service import (
    CorpusQueryService,
    CorpusQuerySettings,
    CorpusServiceBusyError,
    CorpusServiceDeadlineExceededError,
)
from anki_builder_app.practice.domain.models import PracticeCard
from anki_builder_app.deck_content.positioning import FrequencyLookupResult


class CorpusQueryServiceTests(unittest.TestCase):
    def test_expired_frequency_waiter_frees_capacity_without_database_work(self) -> None:
        started, release = threading.Event(), threading.Event()
        service = _service(max_pending=1, queue_timeout_seconds=1.0)
        errors = []
        with (
            patch.object(service, "_reading_provider", return_value=BlockingReadingProvider(started, release)),
            patch("anki_builder_app.corpus_runtime.service.WordFrequencyRepository") as repository,
        ):
            worker = threading.Thread(target=_capture, args=(errors, service.reading_context, _card()))
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                with self.assertRaises(CorpusServiceDeadlineExceededError):
                    service.frequencies(("term",), deadline_monotonic=time.monotonic() + 0.02)
                self.assertEqual(service.health()[:2], (1, 0))
                repository.assert_not_called()
            finally:
                release.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            repository.return_value.frequencies.return_value = FrequencyLookupResult({"next": 4})
            self.assertEqual(service.frequencies(("next",)).counts, {"next": 4})
            self.assertEqual(service.health()[:2], (0, 0))

    def test_expired_frequency_request_never_opens_database(self) -> None:
        service = _service(max_pending=1)
        with patch("anki_builder_app.corpus_runtime.service.WordFrequencyRepository") as repository:
            with self.assertRaises(CorpusServiceDeadlineExceededError):
                service.frequencies(("term",), deadline_monotonic=time.monotonic() - 1)
            repository.assert_not_called()
        self.assertEqual(service.health()[:2], (0, 0))

    def test_frequency_execution_keeps_deadline_and_releases_lane_on_expiry(self) -> None:
        service = _service(max_pending=0)
        clock = [100.0]

        def expired_lookup(terms, *, deadline_monotonic):
            self.assertEqual(deadline_monotonic, 100.25)
            clock[0] = 100.3
            return FrequencyLookupResult({}, "frequency deadline exceeded")

        with (
            patch("anki_builder_app.corpus_runtime.service.time.monotonic", side_effect=lambda: clock[0]),
            patch("anki_builder_app.corpus_runtime.service.WordFrequencyRepository") as repository,
        ):
            repository.return_value.frequencies.side_effect = expired_lookup
            with self.assertRaises(CorpusServiceDeadlineExceededError):
                service.frequencies(("term",), deadline_monotonic=100.25)
        self.assertEqual(service.health()[:2], (0, 0))

    def test_invalid_lane_and_queue_capacity_is_rejected(self) -> None:
        for max_active, max_pending, queue_timeout, message in (
            (0, 0, 1.0, "max_active"),
            (1, -1, 1.0, "max_pending"),
            (1, 0, 0.0, "queue_timeout"),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(
                    ValueError,
                    message,
                ),
            ):
                _service(
                    max_pending=max_pending,
                    max_active=max_active,
                    queue_timeout_seconds=queue_timeout,
                )

    def test_zero_pending_capacity_rejects_a_second_simultaneous_query(self) -> None:
        started = threading.Event()
        release = threading.Event()
        service = _service(max_pending=0)
        provider = BlockingReadingProvider(started, release)
        errors: list[Exception] = []

        with patch.object(service, "_reading_provider", return_value=provider):
            worker = threading.Thread(
                target=lambda: _capture(errors, service.reading_context, _card()),
                daemon=True,
            )
            worker.start()
            self.assertTrue(started.wait(2))
            with self.assertRaises(CorpusServiceBusyError):
                service.reading_context(_card())
            release.set()
            worker.join(2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        active, pending, snapshot = service.health()
        self.assertEqual((active, pending), (0, 0))
        self.assertTrue(snapshot.available)

    def test_pending_query_times_out_and_is_removed_from_queue(self) -> None:
        started = threading.Event()
        release = threading.Event()
        service = _service(max_pending=1, queue_timeout_seconds=0.01)
        provider = BlockingReadingProvider(started, release)

        with patch.object(service, "_reading_provider", return_value=provider):
            worker = threading.Thread(
                target=service.reading_context,
                args=(_card(),),
                daemon=True,
            )
            worker.start()
            self.assertTrue(started.wait(2))
            with self.assertRaisesRegex(CorpusServiceBusyError, "timed out"):
                service.reading_context(_card())
            release.set()
            worker.join(2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(service.health()[:2], (0, 0))

    def test_all_domain_queries_use_release_owned_adapters(self) -> None:
        service = _service(max_pending=1)
        query = CorpusExampleQuery(terms=("term",), pos="Noun")
        expected_lookup = CorpusExampleLookupResult((), ())
        expected_frequency = FrequencyLookupResult({"term": 12})
        reading = StaticReadingProvider()

        with (
            patch(
                "anki_builder_app.corpus_runtime.service.DefaultIndexedCorpusExampleProvider"
            ) as example_provider,
            patch(
                "anki_builder_app.corpus_runtime.service.WordFrequencyRepository"
            ) as frequency_repository,
            patch(
                "anki_builder_app.corpus_runtime.service.IndexedZhwikiDefinitionEvidenceProvider"
            ) as evidence_provider,
            patch.object(service, "_reading_provider", return_value=reading),
        ):
            example_provider.return_value.lookup.return_value = expected_lookup
            frequency_repository.return_value.frequencies.return_value = (
                expected_frequency
            )
            evidence_provider.return_value.collect.return_value = ()

            lookup = service.example_lookup(query)
            self.assertEqual(lookup.candidates, expected_lookup.candidates)
            self.assertEqual(lookup.source_reports, expected_lookup.source_reports)
            self.assertEqual(lookup.release_id, "a" * 64)
            self.assertIs(service.frequencies(("term",)), expected_frequency)
            self.assertEqual(service.reading_context(_card()), "context")
            self.assertEqual(
                service.reading_contexts(_card(), limit=2),
                [("general", "ref", "anchor", "passage")],
            )
            self.assertEqual(
                service.definition_evidence(
                    ("term",),
                    limit=2,
                    candidate_limit=50,
                ),
                (),
            )

        example_provider.return_value.lookup.assert_called_once_with(query)
        configured_sources = example_provider.call_args.args[0]
        self.assertEqual(
            {source.label: source.index_path for source in configured_sources},
            {
                "general": Path("/corpus/general_index.sqlite3"),
                "literary": Path("/corpus/literary_index.sqlite3"),
                "zhwiki": Path("/corpus/zhwiki_index.sqlite3"),
                "mnbvc": Path("/corpus/mnbvc_index.sqlite3"),
                "wmt": Path("/corpus/wmt_index.sqlite3"),
            },
        )
        frequency_repository.return_value.frequencies.assert_called_once_with(("term",), deadline_monotonic=None)
        evidence_provider.return_value.collect.assert_called_once_with(
            ("term",),
            limit=2,
            candidate_limit=50,
        )
        self.assertEqual(reading.context_limit, 2)

    def test_example_lookup_rejects_expired_deadline_before_release_access(self) -> None:
        service = _service(max_pending=1)

        with self.assertRaisesRegex(
            CorpusServiceDeadlineExceededError,
            "before queueing",
        ):
            service.example_lookup(
                CorpusExampleQuery(
                    terms=("term",),
                    pos="Noun",
                    deadline_monotonic=time.monotonic() - 1,
                )
            )

    def test_example_lookup_caps_queue_wait_by_request_deadline(self) -> None:
        started = threading.Event()
        release = threading.Event()
        service = _service(max_pending=1, queue_timeout_seconds=1.0)
        provider = BlockingReadingProvider(started, release)

        with patch.object(service, "_reading_provider", return_value=provider):
            worker = threading.Thread(
                target=service.reading_context,
                args=(_card(),),
                daemon=True,
            )
            worker.start()
            self.assertTrue(started.wait(2))
            with self.assertRaisesRegex(
                CorpusServiceDeadlineExceededError,
                "while queued",
            ):
                service.example_lookup(
                    CorpusExampleQuery(
                        terms=("term",),
                        pos="Noun",
                        deadline_monotonic=time.monotonic() + 0.01,
                    )
                )
            release.set()
            worker.join(2)

        self.assertFalse(worker.is_alive())

    def test_example_lookup_preserves_service_busy_when_queue_limit_wins(self) -> None:
        started = threading.Event()
        release = threading.Event()
        service = _service(max_pending=1, queue_timeout_seconds=0.01)
        provider = BlockingReadingProvider(started, release)

        with patch.object(service, "_reading_provider", return_value=provider):
            worker = threading.Thread(
                target=service.reading_context,
                args=(_card(),),
                daemon=True,
            )
            worker.start()
            self.assertTrue(started.wait(2))
            with self.assertRaisesRegex(CorpusServiceBusyError, "timed out"):
                service.example_lookup(
                    CorpusExampleQuery(
                        terms=("term",),
                        pos="Noun",
                        deadline_monotonic=time.monotonic() + 1,
                    )
                )
            release.set()
            worker.join(2)

        self.assertFalse(worker.is_alive())

    def test_example_lookup_rechecks_deadline_after_lane_admission(self) -> None:
        service = _service(max_pending=1)
        query = CorpusExampleQuery(
            terms=("term",),
            pos="Noun",
            deadline_monotonic=time.monotonic() + 1,
        )

        with (
            patch.object(
                CorpusExampleQuery,
                "deadline_exceeded",
                return_value=True,
            ),
            self.assertRaisesRegex(
                CorpusServiceDeadlineExceededError,
                "while queued",
            ),
        ):
            service.example_lookup(query)

    def test_reading_provider_is_built_from_exact_release_paths(self) -> None:
        service = _service(max_pending=1)

        provider = service._reading_provider()

        self.assertEqual(len(provider.indexes), 3)
        self.assertEqual(provider.indexes[0][0], Path("/corpus/general_index.sqlite3"))
        self.assertEqual(provider.before, 1)
        self.assertEqual(provider.after, 1)


class StaticCatalog:
    def snapshot(self) -> CorpusReleaseSnapshot:
        return CorpusReleaseSnapshot(
            available=True,
            release_id="a" * 64,
            files=(),
        )

    def activate(self) -> CorpusReleaseActivation:
        return CorpusReleaseActivation(
            snapshot=self.snapshot(),
            paths=self.paths(),
        )

    def paths(self):
        return {
            "general_index.sqlite3": Path("/corpus/general_index.sqlite3"),
            "literary_index.sqlite3": Path("/corpus/literary_index.sqlite3"),
            "zhwiki_index.sqlite3": Path("/corpus/zhwiki_index.sqlite3"),
            "mnbvc_index.sqlite3": Path("/corpus/mnbvc_index.sqlite3"),
            "wmt_index.sqlite3": Path("/corpus/wmt_index.sqlite3"),
            "word_frequency.sqlite3": Path("/corpus/word_frequency.sqlite3"),
        }


class BlockingReadingProvider:
    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        self.started = started
        self.release = release

    def context_for_card(self, _card):
        self.started.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocking provider")
        return "context"


class StaticReadingProvider:
    context_limit = 0

    def context_for_card(self, _card):
        return "context"

    def contexts_for_card(self, _card, *, limit):
        self.context_limit = limit
        return [("general", "ref", "anchor", "passage")]


def _service(
    *,
    max_pending: int,
    max_active: int = 1,
    queue_timeout_seconds: float = 1.0,
) -> CorpusQueryService:
    return CorpusQueryService(
        release_catalog=StaticCatalog(),
        settings=CorpusQuerySettings(
            search=CorpusSearchSettings(10, 0.0, 1, False),
            candidate_limit=10,
            reading_before=1,
            reading_after=1,
        ),
        max_active=max_active,
        max_pending=max_pending,
        queue_timeout_seconds=queue_timeout_seconds,
    )


def _capture(errors, function, *args) -> None:
    try:
        function(*args)
    except Exception as exc:
        errors.append(exc)


def _card() -> PracticeCard:
    return PracticeCard(
        note_id=1,
        note_key="note",
        traditional="term",
        simplified="term",
        pos="Noun",
        pinyin="term",
        definition_html="",
        definition_text="",
        example_html="sentence",
        example_text="sentence",
        alt_forms=(),
        fields={},
    )


if __name__ == "__main__":
    unittest.main()
