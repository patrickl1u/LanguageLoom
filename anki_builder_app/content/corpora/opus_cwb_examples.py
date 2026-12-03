"""OPUS CWB corpus example provider."""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
    elapsed_ms,
)
from anki_builder_app.persistence.atomic_file import write_text_atomic

from .example_retrieval import (
    LATENCY_BATCH_BACKGROUND,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusSourcePolicy,
    CorpusSourceReport,
    source_report_details,
)
from .hanlp_filter import sentence_has_valid_term

OPUS_CWB_SOURCE_ID = "opus-cwb"
OPUS_CQP_URL = "https://opus.nlpl.eu/bin/opuscqp.pl"
DEFAULT_OPUS_CWB_CORPORA = ("MultiUN", "News-Commentary11", "OpenSubtitles")

_OPUS_RESULT_RE = re.compile(
    r'<div class="result">(?P<body>.*?)</div>\s*</body>',
    re.IGNORECASE | re.DOTALL,
)
_OPUS_HITS_RE = re.compile(r"<b>(?P<hits>\d+)</b>\s+hits found", re.IGNORECASE)
_OPUS_ROW_RE = re.compile(
    r"<tr><td>(?P<ref>.*?)</td>\s*<td>(?P<sentence>.*?)</td></tr>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class OpusCwbConfig:
    """Settings for public OPUS CWB probing."""

    enabled: bool = False
    corpora: tuple[str, ...] = DEFAULT_OPUS_CWB_CORPORA
    cache_dir: Path = Path("runtime/opus-cwb-cache")
    base_url: str = OPUS_CQP_URL
    showmax: int = 25
    timeout: float = 30.0
    delay: float = 0.5
    user_agent: str = "anki-builder/1.0"

    def __post_init__(self) -> None:
        if not self.base_url.strip():
            raise ValueError("OPUS CWB base_url is required")
        if self.showmax < 1:
            raise ValueError("OPUS CWB showmax must be positive")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("OPUS CWB timeout must be positive and finite")
        if not math.isfinite(self.delay) or self.delay < 0:
            raise ValueError("OPUS CWB delay must be non-negative and finite")
        if not self.user_agent.strip():
            raise ValueError("OPUS CWB user_agent is required")


@dataclass(frozen=True)
class DefaultOpusCwbExampleProvider:
    """Search public OPUS CWB with cache and source reports."""

    config: OpusCwbConfig
    http_client: ExternalHttpClient
    logger: ProviderEventSink | None = None
    log_context: ProviderEventContext | None = None

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        """Return OPUS source policy when enabled."""

        if not self.config.enabled:
            return ()
        return (
            CorpusSourcePolicy(
                source_id=OPUS_CWB_SOURCE_ID,
                display_label="OPUS CWB",
                source_type="opus_cwb",
                latency_class=LATENCY_BATCH_BACKGROUND,
                allowed_in_add_card_auto=False,
                allowed_in_edit_picker=True,
                requires_review_before_auto_apply=True,
                enabled_by_default=True,
            ),
        )

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        """Return OPUS candidates for the requested terms."""

        if not self.config.enabled:
            return CorpusExampleLookupResult((), ())
        if query.enabled_source_ids is not None and OPUS_CWB_SOURCE_ID not in query.enabled_source_ids:
            return CorpusExampleLookupResult((), ())

        started_at = time.perf_counter()
        if query.deadline_exceeded():
            report = self._report(started_at, status="skipped", skipped=True)
            self._record_report(report)
            return CorpusExampleLookupResult((), (report,))

        candidates: list[CorpusExampleCandidate] = []
        seen: set[str] = set()
        scored = 0
        accepted = 0
        pos_rejected = 0
        duplicate = 0
        error = ""
        timed_out = False
        failure_kind = ""
        retryable: bool | None = None
        provider_operation = ""
        http_status: int | None = None
        try:
            for corpus in self.config.corpora:
                for term in query.terms:
                    if query.deadline_exceeded():
                        timed_out = True
                        break
                    html_text = self._cached_query(
                        corpus,
                        term,
                        deadline_monotonic=query.deadline_monotonic or None,
                    )
                    if query.deadline_exceeded():
                        timed_out = True
                        break
                    for hit in parse_opus_hits(html_text, corpus=corpus, query=term):
                        scored += 1
                        if not sentence_has_valid_term(hit.zh, term, card_pos=query.pos):
                            pos_rejected += 1
                            continue
                        if hit.zh in seen:
                            duplicate += 1
                            continue
                        seen.add(hit.zh)
                        example_source, example_flag = anki_example_field_metadata(
                            source=f"opus:{corpus}",
                            flag=corpus,
                        )
                        candidates.append(
                            CorpusExampleCandidate(
                                text=hit.zh,
                                translation="",
                                source=f"opus:{corpus}",
                                source_id=OPUS_CWB_SOURCE_ID,
                                lookup_term=term,
                                example_source=example_source,
                                example_flag=example_flag,
                                source_type="opus_cwb",
                                latency_class=LATENCY_BATCH_BACKGROUND,
                                requires_review_before_auto_apply=True,
                                ref=hit.ref,
                                score=0.0,
                            )
                        )
                        accepted += 1
                        if query.max_results is not None and len(candidates) >= query.max_results:
                            break
                    if query.max_results is not None and len(candidates) >= query.max_results:
                        break
                if timed_out or (query.max_results is not None and len(candidates) >= query.max_results):
                    break
        except ExternalCallError as exc:
            error = str(exc)
            failure_kind = exc.kind.value
            retryable = exc.retryable
            provider_operation = exc.operation
            http_status = exc.status_code
            timed_out = exc.kind in {
                ExternalCallFailureKind.CANCELLED,
                ExternalCallFailureKind.TIMEOUT,
            }
        except Exception as exc:
            error = repr(exc)

        status = "timeout" if timed_out else "error" if error else "hit" if candidates else "miss"
        report = self._report(
            started_at,
            status=status,
            scored_candidates=scored,
            accepted_candidates=accepted,
            pos_rejected_candidates=pos_rejected,
            duplicate_candidates=duplicate,
            timed_out=timed_out,
            error=error,
            failure_kind=failure_kind,
            retryable=retryable,
            provider_operation=provider_operation,
            http_status=http_status,
        )
        self._record_report(report)
        if error:
            return CorpusExampleLookupResult((), (report,))
        return CorpusExampleLookupResult(tuple(candidates), (report,))

    def _cached_query(
        self,
        corpus: str,
        query: str,
        *,
        deadline_monotonic: float | None,
    ) -> str:
        cache_path = opus_cache_file(
            self.config.cache_dir,
            self.config.base_url,
            corpus,
            query,
            self.config.showmax,
        )
        if cache_path.exists():
            return cache_path.read_text(encoding="utf-8", errors="replace")

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        url = opus_query_url(self.config, corpus, query)
        response = self.http_client.execute(
            ExternalHttpRequest(
                provider_id=OPUS_CWB_SOURCE_ID,
                operation="corpus_query",
                method="GET",
                url=url,
                timeout_seconds=self.config.timeout,
                deadline_monotonic=deadline_monotonic,
                accepted_statuses=frozenset({200}),
                headers={"User-Agent": self.config.user_agent},
            )
        )
        encoding = response.encoding or "utf-8"
        try:
            text = response.decode_text(encoding=encoding, errors="replace")
        except LookupError as exc:
            raise ExternalCallError(
                provider_id=OPUS_CWB_SOURCE_ID,
                operation="corpus_query",
                kind=ExternalCallFailureKind.INVALID_RESPONSE,
                message=f"OPUS CWB returned an unknown character encoding {encoding!r}",
                retryable=False,
            ) from exc
        write_text_atomic(cache_path, text)
        if self.config.delay > 0:
            delay = self.config.delay
            if deadline_monotonic is not None:
                delay = min(delay, max(0.0, deadline_monotonic - time.monotonic()))
            if delay > 0:
                time.sleep(delay)
        return text

    def _report(
        self,
        started_at: float,
        *,
        status: str,
        scored_candidates: int = 0,
        accepted_candidates: int = 0,
        pos_rejected_candidates: int = 0,
        duplicate_candidates: int = 0,
        missing: bool = False,
        skipped: bool = False,
        timed_out: bool = False,
        error: str = "",
        failure_kind: str = "",
        retryable: bool | None = None,
        provider_operation: str = "",
        http_status: int | None = None,
    ) -> CorpusSourceReport:
        return CorpusSourceReport(
            source_id=OPUS_CWB_SOURCE_ID,
            source_type="opus_cwb",
            latency_class=LATENCY_BATCH_BACKGROUND,
            status=status,
            elapsed_ms=elapsed_ms(started_at),
            scored_candidates=scored_candidates,
            accepted_candidates=accepted_candidates,
            pos_rejected_candidates=pos_rejected_candidates,
            duplicate_candidates=duplicate_candidates,
            missing=missing,
            skipped=skipped,
            timed_out=timed_out,
            error=error,
            failure_kind=failure_kind,
            retryable=retryable,
            provider_operation=provider_operation,
            http_status=http_status,
        )

    def _record_report(self, report: CorpusSourceReport) -> None:
        if self.logger is None or self.log_context is None:
            return
        self.logger.record("opus_cwb.source_report", context=self.log_context, details=source_report_details(report))


@dataclass(frozen=True)
class OpusHit:
    """One parsed OPUS CWB result row."""

    corpus: str
    query: str
    ref: str
    zh: str
    total_hits: int


def opus_query_url(config: OpusCwbConfig, corpus: str, query: str) -> str:
    """Return the OPUS CWB query URL."""

    params = urllib.parse.urlencode(
        {
            "corpus": corpus,
            "lang": "zh",
            "query": query,
            "showmax": str(config.showmax),
            "style": "horizontal",
        }
    )
    separator = "&" if "?" in config.base_url else "?"
    return f"{config.base_url}{separator}{params}"


def opus_cache_file(cache_dir: Path, base_url: str, corpus: str, query: str, showmax: int) -> Path:
    """Return the deterministic cache path for one OPUS query."""

    key = json.dumps(
        {
            "base_url": base_url,
            "corpus": corpus,
            "query": query,
            "showmax": showmax,
            "lang": "zh",
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    safe_corpus = re.sub(r"[^A-Za-z0-9_.-]+", "_", corpus)
    return cache_dir / safe_corpus / f"{digest}.html"


def parse_opus_hits(html_text: str, *, corpus: str, query: str) -> list[OpusHit]:
    """Parse OPUS CWB result rows from a small HTML response."""

    result_match = _OPUS_RESULT_RE.search(html_text)
    if not result_match:
        return []
    result_html = result_match.group("body")
    hits_match = _OPUS_HITS_RE.search(result_html)
    total_hits = int(hits_match.group("hits")) if hits_match else 0
    hits: list[OpusHit] = []
    for row_match in _OPUS_ROW_RE.finditer(result_html):
        ref = clean_html_cell(row_match.group("ref"))
        zh = clean_html_cell(row_match.group("sentence"))
        if zh:
            hits.append(OpusHit(corpus=corpus, query=query, ref=ref, zh=zh, total_hits=total_hits))
    return hits


def clean_html_cell(value: str) -> str:
    """Return plain text from a small OPUS table cell."""

    value = html.unescape(value or "")
    value = _HTML_TAG_RE.sub("", value)
    value = _SPACE_RE.sub(" ", value)
    return value.strip()


__all__ = [
    "DEFAULT_OPUS_CWB_CORPORA",
    "OPUS_CQP_URL",
    "OPUS_CWB_SOURCE_ID",
    "DefaultOpusCwbExampleProvider",
    "OpusCwbConfig",
    "OpusHit",
    "clean_html_cell",
    "opus_cache_file",
    "opus_query_url",
    "parse_opus_hits",
]
