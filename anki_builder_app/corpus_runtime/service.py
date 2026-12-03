"""Bounded query service that exclusively owns published corpus files."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from anki_builder_app.content.corpora.definition_evidence import (
    IndexedZhwikiDefinitionEvidenceProvider,
)
from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupResult,
    CorpusExampleQuery,
)
from anki_builder_app.content.corpora.index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
)
from anki_builder_app.content.corpora.indexed_examples import (
    DefaultIndexedCorpusExampleProvider,
    configured_active_indexed_corpus_sources,
)
from anki_builder_app.content.definition_lookup import DefinitionEvidenceSentence
from anki_builder_app.content.examples.beginner import BeginnerExamplePolicy, INITIAL_BEGINNER_POLICY
from anki_builder_app.deck_content.positioning import (
    FrequencyLookupResult,
    WordFrequencyRepository,
)
from anki_builder_app.practice.domain.models import PracticeCard
from anki_builder_app.practice.infrastructure.corpus.reading_context import (
    CorpusReadingContextProvider,
)

from .release import CorpusReleaseCatalog, CorpusReleaseSnapshot


class CorpusServiceBusyError(RuntimeError):
    """Raised when the bounded query queue cannot accept more work."""


class CorpusServiceDeadlineExceededError(TimeoutError):
    """Raised when an interactive request exhausts its end-to-end budget."""


class _CorpusServiceQueueTimeoutError(CorpusServiceBusyError):
    """Raised when accepted work exhausts its queue wait budget."""


class _BoundedQueryLane:
    def __init__(self, *, max_active: int, max_pending: int) -> None:
        if max_active < 1:
            raise ValueError("max_active must be at least 1")
        if max_pending < 0:
            raise ValueError("max_pending cannot be negative")
        self._max_active = max_active
        self._max_pending = max_pending
        self._condition = threading.Condition(threading.RLock())
        self._active = 0
        self._waiters: deque[object] = deque()

    @contextmanager
    def acquire(self, timeout_seconds: float) -> Iterator[None]:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        token = object()
        deadline = time.monotonic() + timeout_seconds
        with self._condition:
            if self._active >= self._max_active or self._waiters:
                if len(self._waiters) >= self._max_pending:
                    raise CorpusServiceBusyError(
                        "corpus service queue is full; retry shortly"
                    )
                self._waiters.append(token)
                try:
                    while (
                        self._active >= self._max_active
                        or self._waiters[0] is not token
                    ):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise _CorpusServiceQueueTimeoutError(
                                "corpus service queue wait timed out; retry shortly"
                            )
                        self._condition.wait(remaining)
                    self._waiters.popleft()
                except BaseException:
                    if token in self._waiters:
                        self._waiters.remove(token)
                        self._condition.notify_all()
                    raise
            self._active += 1
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def state(self) -> tuple[int, int]:
        with self._condition:
            return self._active, len(self._waiters)


@dataclass(frozen=True, slots=True)
class CorpusQuerySettings:
    search: CorpusSearchSettings
    candidate_limit: int
    reading_before: int
    reading_after: int
    beginner_policy: BeginnerExamplePolicy = INITIAL_BEGINNER_POLICY


class CorpusQueryService:
    """Serve domain-level queries over one immutable corpus release."""

    def __init__(
        self,
        *,
        release_catalog: CorpusReleaseCatalog,
        settings: CorpusQuerySettings,
        max_active: int,
        max_pending: int,
        queue_timeout_seconds: float,
    ) -> None:
        if queue_timeout_seconds <= 0:
            raise ValueError("queue_timeout_seconds must be positive")
        self.release_catalog = release_catalog
        self.settings = settings
        self.queue_timeout_seconds = queue_timeout_seconds
        self._lane = _BoundedQueryLane(
            max_active=max_active,
            max_pending=max_pending,
        )

    def health(self) -> tuple[int, int, CorpusReleaseSnapshot]:
        """Return bounded-lane and active-release state."""

        active, pending = self._lane.state()
        return active, pending, self.release_catalog.snapshot()

    def example_lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        queue_timeout = self._example_queue_timeout(query)
        deadline_limited = queue_timeout < self.queue_timeout_seconds
        try:
            with self._lane.acquire(queue_timeout):
                if query.deadline_exceeded():
                    raise CorpusServiceDeadlineExceededError(
                        "corpus example lookup deadline exceeded while queued"
                    )
                activation = self.release_catalog.activate()
                paths = activation.paths
                provider = DefaultIndexedCorpusExampleProvider(
                    configured_active_indexed_corpus_sources(
                        general_index_path=paths["general_index.sqlite3"],
                        literary_index_path=paths["literary_index.sqlite3"],
                        zhwiki_index_path=paths["zhwiki_index.sqlite3"],
                        mnbvc_index_path=paths["mnbvc_index.sqlite3"],
                        wmt_index_path=paths["wmt_index.sqlite3"],
                    ),
                    self.settings.search,
                    candidate_limit=self.settings.candidate_limit,
                    beginner_policy=self.settings.beginner_policy,
                )
                result = provider.lookup(query)
                return CorpusExampleLookupResult(
                    candidates=result.candidates,
                    source_reports=result.source_reports,
                    release_id=activation.snapshot.release_id,
                )
        except _CorpusServiceQueueTimeoutError as exc:
            if deadline_limited:
                raise CorpusServiceDeadlineExceededError(
                    "corpus example lookup deadline exceeded while queued"
                ) from exc
            raise

    def frequencies(
        self, terms: Sequence[str], *, deadline_monotonic: float | None = None
    ) -> FrequencyLookupResult:
        queue_timeout = self.queue_timeout_seconds
        if deadline_monotonic is not None:
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0:
                raise CorpusServiceDeadlineExceededError(
                    "corpus frequency deadline exceeded before queueing"
                )
            queue_timeout = min(queue_timeout, remaining)
        try:
            with self._lane.acquire(queue_timeout):
                if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                    raise CorpusServiceDeadlineExceededError(
                        "corpus frequency deadline exceeded while queued"
                    )
                paths = self.release_catalog.paths()
                result = WordFrequencyRepository(paths["word_frequency.sqlite3"]).frequencies(
                    terms, deadline_monotonic=deadline_monotonic
                )
                if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                    raise CorpusServiceDeadlineExceededError(
                        "corpus frequency deadline exceeded during lookup"
                    )
                return result
        except _CorpusServiceQueueTimeoutError as exc:
            if queue_timeout < self.queue_timeout_seconds:
                raise CorpusServiceDeadlineExceededError(
                    "corpus frequency deadline exceeded while queued"
                ) from exc
            raise

    def reading_context(self, card: PracticeCard) -> str | None:
        with self._lane.acquire(self.queue_timeout_seconds):
            return self._reading_provider().context_for_card(card)

    def reading_contexts(
        self,
        card: PracticeCard,
        *,
        limit: int,
    ) -> list[tuple[str, str, str, str]]:
        with self._lane.acquire(self.queue_timeout_seconds):
            return self._reading_provider().contexts_for_card(card, limit=limit)

    def definition_evidence(
        self,
        terms: Sequence[str],
        *,
        limit: int,
        candidate_limit: int,
    ) -> tuple[DefinitionEvidenceSentence, ...]:
        with self._lane.acquire(self.queue_timeout_seconds):
            paths = self.release_catalog.paths()
            provider = IndexedZhwikiDefinitionEvidenceProvider(
                paths["zhwiki_index.sqlite3"],
                self.settings.search,
            )
            return provider.collect(
                terms,
                limit=limit,
                candidate_limit=candidate_limit,
            )

    def _reading_provider(self) -> CorpusReadingContextProvider:
        paths = self.release_catalog.paths()
        return CorpusReadingContextProvider(
            indexes=(
                (paths["general_index.sqlite3"], IndexedCorpusSearcher),
                (paths["literary_index.sqlite3"], IndexedCorpusSearcher),
                (paths["zhwiki_index.sqlite3"], ChineseOnlyIndexedCorpusSearcher),
            ),
            search_settings=self.settings.search,
            before=self.settings.reading_before,
            after=self.settings.reading_after,
        )

    def _example_queue_timeout(self, query: CorpusExampleQuery) -> float:
        if not query.deadline_monotonic:
            return self.queue_timeout_seconds
        remaining = query.deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise CorpusServiceDeadlineExceededError(
                "corpus example lookup deadline exceeded before queueing"
            )
        return min(self.queue_timeout_seconds, remaining)


__all__ = [
    "CorpusQueryService",
    "CorpusQuerySettings",
    "CorpusServiceBusyError",
    "CorpusServiceDeadlineExceededError",
]
