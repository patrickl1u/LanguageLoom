"""Mandarin candidate lookup for the Beginner chooser only."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal, Protocol

from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.content.examples.providers import ExampleResult
from anki_builder_app.external.calls import ExternalCallError, external_call_failure_details
from anki_builder_app.observability.provider_events import ProviderEventContext, ProviderEventSink, elapsed_ms


@dataclass(frozen=True)
class BeginnerCandidateResult:
    candidates: tuple[ExampleResult, ...]
    status: Literal["complete", "partial", "unavailable"]
    reason: str = ""


class BeginnerExampleCandidateProvider(Protocol):
    def find_candidates(self, *, term: str, pos: str, preserve_script_distinctions: bool, deadline_monotonic: float) -> BeginnerCandidateResult:
        """Return eligible candidates; callers own teaching-value preferences."""


@dataclass(frozen=True)
class BeginnerTatoebaCandidateProvider:
    source_adapter: TatoebaExampleSource
    cache_scope: str
    logger: ProviderEventSink | None = None
    log_context: ProviderEventContext | None = None

    def __post_init__(self) -> None:
        if not self.cache_scope.strip():
            raise ValueError("BeginnerTatoebaCandidateProvider requires a cache_scope")

    def find_candidates(self, *, term: str, pos: str, preserve_script_distinctions: bool, deadline_monotonic: float) -> BeginnerCandidateResult:
        started = time.perf_counter()
        details: dict[str, object] = {"terms": [term], "pos": pos}
        try:
            batch = self.source_adapter.fetch_beginner_candidates(term, pos, cache_scope=self.cache_scope, preserve_script_distinctions=preserve_script_distinctions, deadline_monotonic=deadline_monotonic)
        except ExternalCallError as exc:
            details.update(status="unavailable", hit=False, **external_call_failure_details(exc))
            return BeginnerCandidateResult((), "unavailable", exc.kind.value)
        except Exception as exc:
            details.update(status="error", hit=False, error=repr(exc))
            raise
        else:
            rows = batch.candidates
            status: Literal["complete", "partial"] = "complete" if batch.complete else "partial"
            details.update(status=status, hit=bool(rows), candidates=len(rows), reason="" if batch.complete else "deadline")
            return BeginnerCandidateResult(tuple(
                ExampleResult(text=row["text"], translation=row["translation"], source="tatoeba", flag="")
                for row in rows
            ), status, "" if batch.complete else "deadline")
        finally:
            if self.logger is not None and self.log_context is not None:
                details["elapsed_ms"] = elapsed_ms(started)
                self.logger.record("tatoeba.beginner_candidates", context=self.log_context, details=details)
