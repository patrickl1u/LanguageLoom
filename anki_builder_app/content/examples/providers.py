"""Example sentence providers using Strategy and Chain of Responsibility patterns."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
    elapsed_ms,
)
from anki_builder_app.content.examples.hanlp_tatoeba import TatoebaExampleSource
from anki_builder_app.external.calls import ExternalCallError, external_call_failure_details

@dataclass(frozen=True)
class ExampleResult:
    """Sentence text plus metadata returned by an example provider."""

    text: str
    flag: str
    source: str
    translation: str = ""


class ExampleProvider(Protocol):
    """Strategy interface for example lookup providers."""

    def find(self, *, term: str, primary: str, secondary: str, pos: str) -> ExampleResult | None:
        """Return a matching example or None."""


@dataclass(frozen=True)
class TatoebaExampleProvider:
    """Find examples from Tatoeba/HanLP after local corpora miss."""

    source_adapter: TatoebaExampleSource
    cache_scope: str
    language_code: str
    logger: ProviderEventSink | None = None
    log_context: ProviderEventContext | None = None

    source = "tatoeba"

    def __post_init__(self) -> None:
        if not self.cache_scope.strip():
            raise ValueError("TatoebaExampleProvider requires a cache_scope")
        if not self.language_code.strip():
            raise ValueError("TatoebaExampleProvider requires a language_code")

    def find(self, *, term: str, primary: str, secondary: str, pos: str) -> ExampleResult | None:
        """Return the first Tatoeba example for secondary or primary form."""
        started_at = time.perf_counter()
        lookup_terms: list[str] = []
        try:
            result = None
            if secondary:
                lookup_terms.append(secondary)
                result = self.source_adapter.fetch_best_example(
                    secondary,
                    pos,
                    cache_scope=self.cache_scope,
                    language_code=self.language_code,
                )
            if not result:
                fallback_term = primary or term
                if fallback_term and fallback_term not in lookup_terms:
                    lookup_terms.append(fallback_term)
                result = self.source_adapter.fetch_best_example(
                    fallback_term,
                    pos,
                    cache_scope=self.cache_scope,
                    language_code=self.language_code,
                )
        except ExternalCallError as exc:
            self._record(
                "tatoeba.lookup",
                {
                    "elapsed_ms": elapsed_ms(started_at),
                    "terms": lookup_terms,
                    "pos": pos,
                    "hit": False,
                    "status": "error",
                }
                | external_call_failure_details(exc),
            )
            return None
        except Exception as exc:
            self._record(
                "tatoeba.lookup",
                {
                    "elapsed_ms": elapsed_ms(started_at),
                    "terms": lookup_terms,
                    "pos": pos,
                    "hit": False,
                    "status": "error",
                    "error": repr(exc),
                },
            )
            raise

        self._record(
            "tatoeba.lookup",
            {
                "elapsed_ms": elapsed_ms(started_at),
                "terms": lookup_terms,
                "pos": pos,
                "hit": bool(result),
                "status": "hit" if result else "miss",
            },
        )
        if not result:
            return None
        return ExampleResult(
            text=str(result.get("text", "")).strip(),
            flag="",
            source=self.source,
            translation=str(result.get("translation", "")).strip(),
        )

    def _record(self, event_type: str, details: dict[str, Any]) -> None:
        if self.logger is None or self.log_context is None:
            return
        self.logger.record(event_type, context=self.log_context, details=details)
