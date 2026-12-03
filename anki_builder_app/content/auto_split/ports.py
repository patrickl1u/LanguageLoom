"""Injected ports used by the Auto-Split policy and provider runtime."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, TypeVar

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleLookupResult,
    CorpusExampleQuery,
)

from .models import (
    AutoSplitCandidateReviewOutcome,
    AutoSplitCorpusCandidate,
    AutoSplitDeterministicDecision,
    AutoSplitLinguisticAnalysis,
    AutoSplitProposal,
    AutoSplitQualificationStageTrace,
    AutoSplitRequest,
    AutoSplitReviewCase,
    AutoSplitSenseInput,
)
from anki_builder_app.content.examples.readability import ChineseFrequencyLookup


class SenseAutoSplitProvider(Protocol):
    def propose(
        self,
        request: AutoSplitRequest,
        *,
        progress: Callable[[object], None] | None = None,
    ) -> AutoSplitProposal: ...


class AutoSplitCandidateReviewer(Protocol):
    def verify_model(self, *, deadline_monotonic: float) -> None: ...

    def preload_model(self, *, deadline_monotonic: float) -> None: ...

    def review_many(
        self,
        review_cases: tuple[AutoSplitReviewCase, ...],
        *,
        deadline_monotonic: float,
    ) -> tuple[AutoSplitCandidateReviewOutcome, ...]: ...


class AutoSplitDeterministicPolicy(Protocol):
    def screen(
        self,
        *,
        sense: AutoSplitSenseInput,
        candidate: AutoSplitCorpusCandidate,
        analysis: AutoSplitLinguisticAnalysis,
    ) -> AutoSplitDeterministicDecision: ...


class AutoSplitLinguisticAnalyzer(Protocol):
    @property
    def identity(self) -> str: ...

    def prepare(self, *, deadline_monotonic: float) -> None: ...

    def analyze(
        self,
        sentence: str,
        *,
        deadline_monotonic: float,
    ) -> AutoSplitLinguisticAnalysis: ...


class AutoSplitProposalCache(Protocol):
    def get(self, key: str) -> AutoSplitProposal | None: ...

    def put(self, key: str, proposal: AutoSplitProposal) -> None: ...


_T = TypeVar("_T")


class AutoSplitWorkCoordinator(Protocol):
    def run(
        self,
        key: str,
        operation: Callable[[float], _T],
        *,
        requester_key: str,
        queue_deadline_monotonic: float,
        execution_timeout_seconds: float,
        progress: Callable[[object], None] | None = None,
    ) -> _T: ...


class AutoSplitPolicyEvidenceSink(Protocol):
    def record(
        self,
        event: str,
        fields: tuple[tuple[str, str | int | float | bool], ...],
    ) -> None: ...


class AutoSplitQualificationTraceSink(Protocol):
    def record(self, trace: AutoSplitQualificationStageTrace) -> None: ...


class NoOpAutoSplitQualificationTraceSink:
    """Discard qualification traces during normal application operation."""

    def record(self, trace: AutoSplitQualificationStageTrace) -> None:
        del trace


class AutoSplitCorpusLookup(ChineseFrequencyLookup, Protocol):
    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult: ...

class AutoSplitCorpusReleaseIdentity(Protocol):
    def current_release_id(self, *, deadline_monotonic: float) -> str: ...
