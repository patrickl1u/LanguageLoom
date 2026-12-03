"""Provider-level indexed corpus example lookup."""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from anki_builder_app.content.examples.metadata import anki_example_field_metadata
from anki_builder_app.languages.chinese.script import to_simplified
from anki_builder_app.observability.provider_events import (
    ProviderEventContext,
    ProviderEventSink,
    elapsed_ms,
)

from .example_retrieval import (
    LATENCY_BATCH_BACKGROUND,
    LATENCY_SYNC,
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusSourcePolicy,
    CorpusSourceReport,
    source_report_details,
)
from .hanlp_filter import sentence_has_valid_term
from anki_builder_app.content.examples.beginner import (
    BeginnerExamplePolicy, INITIAL_BEGINNER_POLICY, BEGINNER_SELECTION_POLICY,
    BEGINNER_POOL_LIMIT, preliminary_score,
)
from .index import (
    ChineseOnlyIndexedCorpusSearcher,
    CorpusSearchSettings,
    IndexedCorpusSearcher,
    IndexedCorpusSearchTask,
    IndexedCorpusTermSearchResult,
    search_indexed_corpora,
)
from .models import SearchResult

EXAMPLE_SOURCE_GENERAL = "general"
EXAMPLE_SOURCE_LITERARY = "literary"
EXAMPLE_SOURCE_ZHWIKI = "zhwiki"
EXAMPLE_SOURCE_MNBVC = "mnbvc"
EXAMPLE_SOURCE_OPUS_LOCAL = "opus-local"
EXAMPLE_SOURCE_WMT = "wmt"
DEFAULT_MAX_INDEXED_CORPUS_CANDIDATES = 30
INDEXED_CORPUS_RESULT_OVERSAMPLE_FACTOR = 10
BEGINNER_INDEX_TIME_FRACTION = 0.7


class SearchIndexedCorpora(Protocol):
    """Callable boundary for searching configured indexed corpus tasks."""

    def __call__(
        self,
        tasks: list[IndexedCorpusSearchTask],
        *,
        limit: int,
        settings: CorpusSearchSettings,
    ) -> list[IndexedCorpusTermSearchResult]:
        """Return ordered term results using explicit search settings."""


class CorpusTermValidator(Protocol):
    def __call__(self, sentence: str, term: str, *, card_pos: str | None = None) -> bool: ...


def _beginner_match_order(
    results: list[IndexedCorpusTermSearchResult],
    policy: BeginnerExamplePolicy,
) -> list[tuple[IndexedCorpusTermSearchResult, SearchResult]]:
    """Try promising matches first when POS validation has a short deadline."""

    matches = [
        (result, match)
        for result in results if result.error is None
        for match in result.matches
    ]
    def match_order(item: tuple[IndexedCorpusTermSearchResult, SearchResult]) -> tuple[bool, float]:
        match = item[1]
        defect, score = preliminary_score(match.zh, match.en, match.example.ref or "", policy)
        return defect, -score

    matches.sort(key=match_order)
    return matches


@dataclass(frozen=True)
class IndexedCorpusSource:
    """Configured indexed corpus source."""

    label: str
    index_path: Path
    searcher_cls: type[IndexedCorpusSearcher] = IndexedCorpusSearcher
    source_type: str = "sqlite_index"
    display_label: str = ""
    latency_class: str = LATENCY_SYNC
    requires_review_before_auto_apply: bool = False
    allowed_in_add_card_auto: bool = True
    allowed_in_edit_picker: bool = True
    enabled_by_default: bool = True

    def policy(self) -> CorpusSourcePolicy:
        """Return the generic source policy for this indexed source."""

        return CorpusSourcePolicy(
            source_id=self.label,
            display_label=self.display_label or self.label,
            source_type=self.source_type,
            latency_class=self.latency_class,
            allowed_in_add_card_auto=self.allowed_in_add_card_auto,
            allowed_in_edit_picker=self.allowed_in_edit_picker,
            requires_review_before_auto_apply=self.requires_review_before_auto_apply,
            enabled_by_default=self.enabled_by_default,
            index_path=self.index_path,
        )


@dataclass(frozen=True)
class DefaultIndexedCorpusExampleProvider:
    """Search the configured Chinese indexed corpus databases."""

    sources: tuple[IndexedCorpusSource, ...]
    search_settings: CorpusSearchSettings
    candidate_limit: int = DEFAULT_MAX_INDEXED_CORPUS_CANDIDATES
    search_corpora: SearchIndexedCorpora = search_indexed_corpora
    logger: ProviderEventSink | None = None
    log_context: ProviderEventContext | None = None
    beginner_policy: BeginnerExamplePolicy = INITIAL_BEGINNER_POLICY
    validate_term: CorpusTermValidator = sentence_has_valid_term

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        """Return configured indexed source policies."""

        return tuple(source.policy() for source in self.sources)

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        """Return indexed corpus candidates and source reports."""

        started_at = time.perf_counter()
        lookup_terms = _normalize_terms(query.terms)
        enabled_sources = set(query.enabled_source_ids) if query.enabled_source_ids is not None else None
        if not lookup_terms:
            self._record_lookup(
                started_at,
                status="no_terms",
                lookup_terms=lookup_terms,
                pos=query.pos,
                enabled_sources=enabled_sources,
                search_task_count=0,
                result_count=0,
                source_reports=(),
            )
            return CorpusExampleLookupResult((), ())

        search_tasks, report_rows = self._search_tasks(
            lookup_terms,
            enabled_sources=enabled_sources,
            log_prefix=query.log_prefix,
            log_missing_indexes=query.log_missing_indexes,
            deadline_exceeded=query.deadline_exceeded(),
        )
        if not search_tasks:
            source_reports = tuple(self._source_report_from_row(row, started_at) for row in report_rows.values())
            self._record_source_reports(source_reports)
            self._record_lookup(
                started_at,
                status="no_search_tasks",
                lookup_terms=lookup_terms,
                pos=query.pos,
                enabled_sources=enabled_sources,
                search_task_count=0,
                result_count=0,
                source_reports=source_reports,
            )
            return CorpusExampleLookupResult((), source_reports)

        examples: list[CorpusExampleCandidate] = []
        beginner = query.selection_policy == BEGINNER_SELECTION_POLICY
        seen: set[str] = set()
        source_configs = {source.label: source for source in self.sources}
        for task in search_tasks:
            if task.label not in report_rows:
                report_rows[task.label] = _report_row(source_configs[task.label])
        try:
            candidate_limit = self._candidate_limit(query)
            search_deadline = query.deadline_monotonic
            if beginner and search_deadline:
                # SQL can spend the full request on one-character LIKE scans.
                # Preserve time to validate and rank the rows it already found.
                now = time.monotonic()
                search_deadline = now + max(0.0, search_deadline - now) * BEGINNER_INDEX_TIME_FRACTION
            search_settings = replace(
                self.search_settings,
                candidate_limit=candidate_limit,
                deadline_monotonic=search_deadline,
                selection_policy=query.selection_policy,
                beginner_policy=self.beginner_policy,
            )
            search_results = self.search_corpora(
                search_tasks,
                limit=candidate_limit,
                settings=search_settings,
            )

            def result_events() -> Iterator[tuple[IndexedCorpusTermSearchResult, SearchResult | None]]:
                if beginner:
                    # Preserve every source status, then spend bounded POS work
                    # on the strongest matches across all sources.
                    for result in search_results:
                        yield result, None
                    yield from _beginner_match_order(search_results, self.beginner_policy)
                else:
                    for result in search_results:
                        yield result, None
                        if result.error is None:
                            for candidate in result.matches:
                                yield result, candidate

            for search_result, match in result_events():
                source_config = source_configs.get(search_result.task.label)
                report_row = report_rows.setdefault(
                    search_result.task.label,
                    _report_row(source_config) if source_config is not None else _unknown_report_row(search_result.task.label),
                )
                if (
                    query.max_results_per_source is not None
                    and report_row["accepted_candidates"] >= query.max_results_per_source
                ):
                    continue
                if match is None:
                    if search_result.timed_out:
                        report_row["timed_out"] = True
                        self._record(
                            "indexed_corpus.source_timeout",
                            {
                                "source": search_result.task.label,
                                "term": search_result.term,
                                "candidate_limit": candidate_limit,
                            },
                        )
                    if search_result.error is not None:
                        report_row["error"] = repr(search_result.error)
                        if not self._record(
                            "indexed_corpus.source_error",
                            {
                                "source": search_result.task.label,
                                "term": search_result.term,
                                "error": repr(search_result.error),
                            },
                        ):
                            print(
                                f"  [{query.log_prefix}] corpus search failed "
                                f"({search_result.task.label}, {search_result.term}): {search_result.error}"
                            )
                    continue
                if beginner and query.deadline_exceeded():
                    report_row["timed_out"] = True
                    continue
                report_row["scored_candidates"] += 1
                if query.validation_mode == "standard" and not self.validate_term(
                    match.zh,
                    search_result.term,
                    card_pos=query.pos,
                ):
                    report_row["pos_rejected_candidates"] += 1
                    continue
                if not beginner and match.zh in seen:
                    report_row["duplicate_candidates"] += 1
                    continue
                seen.add(match.zh)
                match_source = str(getattr(match, "source", "") or "")
                example_source, example_flag = anki_example_field_metadata(
                    source=match_source or search_result.task.label,
                    flag=match_source or search_result.task.label,
                )
                ref = str(getattr(getattr(match, "example", None), "ref", "") or "")
                examples.append(
                    CorpusExampleCandidate(
                        text=match.zh,
                        translation=getattr(match, "en", ""),
                        source=match_source,
                        source_id=search_result.task.label,
                        lookup_term=search_result.term,
                        example_source=example_source,
                        example_flag=example_flag,
                        source_type=source_config.source_type if source_config else "sqlite_index",
                        latency_class=source_config.latency_class if source_config else LATENCY_SYNC,
                        requires_review_before_auto_apply=(
                            query.validation_mode == "caller_owned"
                            or (
                                source_config.requires_review_before_auto_apply
                                if source_config
                                else False
                            )
                        ),
                        ref=ref,
                        score=float(getattr(match, "score", 0.0) or 0.0),
                    )
                )
                report_row["accepted_candidates"] += 1
                if not beginner and query.max_results is not None and len(examples) >= query.max_results:
                    break
        except Exception as exc:
            source_reports = tuple(self._source_report_from_row(row, started_at) for row in report_rows.values())
            self._record_source_reports(source_reports)
            self._record_lookup(
                started_at,
                status="error",
                lookup_terms=lookup_terms,
                pos=query.pos,
                enabled_sources=enabled_sources,
                search_task_count=len(search_tasks),
                result_count=len(examples),
                source_reports=source_reports,
                extra={"error": repr(exc)},
            )
            raise

        if beginner:
            def beginner_order(candidate: CorpusExampleCandidate) -> tuple[bool, float]:
                defect, score = preliminary_score(candidate.text, candidate.translation, candidate.ref, self.beginner_policy)
                return defect, -score
            examples.sort(key=beginner_order)
            unique: dict[str, CorpusExampleCandidate] = {}
            for example in examples:
                key = (example.text.strip() if query.preserve_script_distinctions
                       else to_simplified(example.text.strip()))
                previous = unique.get(key)
                if previous is None or (
                    not previous.translation.strip() and example.translation.strip()
                ):
                    # Keep one original record, including its translation and
                    # attribution, before duplicates can consume the pool cap.
                    unique[key] = example
            # A translated replacement can have a different quality score.
            # Rank the retained records rather than inheriting the old slot.
            examples = sorted(unique.values(), key=beginner_order)[
                :min(query.max_results or BEGINNER_POOL_LIMIT, BEGINNER_POOL_LIMIT)
            ]
        source_reports = tuple(self._source_report_from_row(row, started_at) for row in report_rows.values())
        self._record_source_reports(source_reports)
        self._record_lookup(
            started_at,
            status="hit" if examples else "miss",
            lookup_terms=lookup_terms,
            pos=query.pos,
            enabled_sources=enabled_sources,
            search_task_count=len(search_tasks),
            result_count=len(examples),
            source_reports=source_reports,
        )
        return CorpusExampleLookupResult(tuple(examples), source_reports)

    def _candidate_limit(self, query: CorpusExampleQuery) -> int:
        """Bound interactive SQLite work while retaining result oversampling."""

        requested_limit = (
            query.max_results
            if query.max_results is not None
            else query.max_results_per_source
        )
        if requested_limit is None:
            return self.candidate_limit
        requested_budget = max(
            DEFAULT_MAX_INDEXED_CORPUS_CANDIDATES,
            requested_limit * INDEXED_CORPUS_RESULT_OVERSAMPLE_FACTOR,
        )
        return min(self.candidate_limit, requested_budget)

    def _search_tasks(
        self,
        terms: tuple[str, ...],
        *,
        enabled_sources: set[str] | None,
        log_prefix: str,
        log_missing_indexes: bool,
        deadline_exceeded: bool,
    ) -> tuple[list[IndexedCorpusSearchTask], dict[str, dict[str, Any]]]:
        search_tasks: list[IndexedCorpusSearchTask] = []
        report_rows: dict[str, dict[str, Any]] = {}
        for source in self.sources:
            if enabled_sources is not None and source.label not in enabled_sources:
                continue
            if deadline_exceeded:
                report_rows[source.label] = _report_row(
                    source,
                    status="timeout",
                    skipped=True,
                    timed_out=True,
                )
                continue
            if not source.index_path.exists():
                report_rows[source.label] = _report_row(source, status="missing_index", missing=True, skipped=True)
                if log_missing_indexes:
                    if not self._record(
                        "indexed_corpus.missing_index",
                        {
                            "source": source.label,
                            "index_path": source.index_path,
                        },
                    ):
                        print(f"  [{log_prefix}] corpus index not found: {source.index_path}")
                continue
            search_tasks.append(
                IndexedCorpusSearchTask(
                    index_path=source.index_path,
                    label=source.label,
                    terms=terms,
                    searcher_cls=source.searcher_cls,
                )
            )
        return search_tasks, report_rows

    def _record_lookup(
        self,
        started_at: float,
        *,
        status: str,
        lookup_terms: tuple[str, ...],
        pos: str,
        enabled_sources: set[str] | None,
        search_task_count: int,
        result_count: int,
        source_reports: tuple[CorpusSourceReport, ...],
        extra: dict[str, Any] | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "elapsed_ms": elapsed_ms(started_at),
            "terms": lookup_terms,
            "pos": pos,
            "enabled_sources": sorted(enabled_sources) if enabled_sources is not None else None,
            "search_task_count": search_task_count,
            "result_count": result_count,
            "status": status,
            "source_report_count": len(source_reports),
            "missing_source_count": sum(1 for report in source_reports if report.missing),
            "skipped_source_count": sum(1 for report in source_reports if report.skipped),
            "timeout_source_count": sum(1 for report in source_reports if report.timed_out),
            "error_source_count": sum(1 for report in source_reports if report.error),
        }
        if extra:
            details.update(extra)
        self._record("indexed_corpus.lookup", details)

    def _record_source_reports(self, reports: tuple[CorpusSourceReport, ...]) -> None:
        for report in reports:
            self._record("indexed_corpus.source_report", source_report_details(report))

    def _source_report_from_row(self, row: dict[str, Any], started_at: float) -> CorpusSourceReport:
        status = str(row.get("status") or "")
        if row.get("error"):
            status = "error"
        elif row.get("timed_out"):
            status = "timeout"
        elif row.get("accepted_candidates"):
            status = "hit"
        elif not status:
            status = "miss"
        return CorpusSourceReport(
            source_id=str(row.get("source_id") or ""),
            source_type=str(row.get("source_type") or ""),
            latency_class=str(row.get("latency_class") or ""),
            status=status,
            elapsed_ms=elapsed_ms(started_at),
            scored_candidates=int(row.get("scored_candidates") or 0),
            accepted_candidates=int(row.get("accepted_candidates") or 0),
            pos_rejected_candidates=int(row.get("pos_rejected_candidates") or 0),
            duplicate_candidates=int(row.get("duplicate_candidates") or 0),
            missing=bool(row.get("missing")),
            skipped=bool(row.get("skipped")),
            timed_out=bool(row.get("timed_out")),
            error=str(row.get("error") or ""),
        )

    def _record(self, event_type: str, details: dict[str, Any]) -> bool:
        if self.logger is None or self.log_context is None:
            return False
        self.logger.record(event_type, context=self.log_context, details=details)
        return True


def _report_row(
    source: IndexedCorpusSource,
    *,
    status: str = "",
    missing: bool = False,
    skipped: bool = False,
    timed_out: bool = False,
) -> dict[str, Any]:
    return {
        "source_id": source.label,
        "source_type": source.source_type,
        "latency_class": source.latency_class,
        "status": status,
        "missing": missing,
        "skipped": skipped,
        "timed_out": timed_out,
        "error": "",
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "duplicate_candidates": 0,
    }


def _unknown_report_row(source_id: str) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source_type": "unknown",
        "latency_class": "",
        "status": "",
        "missing": False,
        "skipped": False,
        "timed_out": False,
        "error": "",
        "scored_candidates": 0,
        "accepted_candidates": 0,
        "pos_rejected_candidates": 0,
        "duplicate_candidates": 0,
    }


def configured_indexed_corpus_sources(
    *,
    general_index_path: Path,
    literary_index_path: Path,
    zhwiki_index_path: Path,
    mnbvc_index_path: Path,
    opus_local_index_path: Path,
    wmt_index_path: Path,
) -> tuple[IndexedCorpusSource, ...]:
    """Return configured indexed corpus source definitions."""

    active_sources = configured_active_indexed_corpus_sources(
        general_index_path=general_index_path,
        literary_index_path=literary_index_path,
        zhwiki_index_path=zhwiki_index_path,
        mnbvc_index_path=mnbvc_index_path,
        wmt_index_path=wmt_index_path,
    )
    return (
        *active_sources[:4],
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_OPUS_LOCAL,
            display_label="OPUS local",
            index_path=opus_local_index_path,
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            source_type="local_opus_index",
            latency_class=LATENCY_BATCH_BACKGROUND,
            requires_review_before_auto_apply=True,
            allowed_in_add_card_auto=False,
        ),
        active_sources[4],
    )


def configured_active_indexed_corpus_sources(
    *,
    general_index_path: Path,
    literary_index_path: Path,
    zhwiki_index_path: Path,
    mnbvc_index_path: Path,
    wmt_index_path: Path,
) -> tuple[IndexedCorpusSource, ...]:
    """Return the exact indexed source set published in a corpus release."""

    return (
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_GENERAL,
            display_label="General corpora",
            index_path=general_index_path,
            searcher_cls=IndexedCorpusSearcher,
        ),
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_LITERARY,
            display_label="Literary corpora",
            index_path=literary_index_path,
            searcher_cls=IndexedCorpusSearcher,
        ),
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_ZHWIKI,
            display_label="zhwiki",
            index_path=zhwiki_index_path,
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
        ),
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_MNBVC,
            display_label="MNBVC",
            index_path=mnbvc_index_path,
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            source_type="local_mnbvc_index",
            latency_class=LATENCY_BATCH_BACKGROUND,
            requires_review_before_auto_apply=True,
            allowed_in_add_card_auto=False,
        ),
        IndexedCorpusSource(
            label=EXAMPLE_SOURCE_WMT,
            display_label="WMT",
            index_path=wmt_index_path,
            searcher_cls=ChineseOnlyIndexedCorpusSearcher,
            source_type="local_wmt_index",
            latency_class=LATENCY_BATCH_BACKGROUND,
            requires_review_before_auto_apply=True,
            allowed_in_add_card_auto=False,
        ),
    )


def configured_active_corpus_source_policies() -> tuple[CorpusSourcePolicy, ...]:
    """Return path-free policies advertised by the shared corpus client."""

    placeholder = Path("/shared-corpus")
    return tuple(
        replace(source.policy(), index_path=None)
        for source in configured_active_indexed_corpus_sources(
            general_index_path=placeholder / "general_index.sqlite3",
            literary_index_path=placeholder / "literary_index.sqlite3",
            zhwiki_index_path=placeholder / "zhwiki_index.sqlite3",
            mnbvc_index_path=placeholder / "mnbvc_index.sqlite3",
            wmt_index_path=placeholder / "wmt_index.sqlite3",
        )
    )


def _normalize_terms(terms: Iterable[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for term in terms:
        value = term.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return tuple(normalized)


__all__ = [
    "DEFAULT_MAX_INDEXED_CORPUS_CANDIDATES",
    "EXAMPLE_SOURCE_GENERAL",
    "EXAMPLE_SOURCE_LITERARY",
    "EXAMPLE_SOURCE_MNBVC",
    "EXAMPLE_SOURCE_OPUS_LOCAL",
    "EXAMPLE_SOURCE_WMT",
    "EXAMPLE_SOURCE_ZHWIKI",
    "DefaultIndexedCorpusExampleProvider",
    "IndexedCorpusSource",
    "configured_active_corpus_source_policies",
    "configured_active_indexed_corpus_sources",
    "configured_indexed_corpus_sources",
]
