"""Generic corpus example retrieval contracts."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypeAlias

LATENCY_SYNC = "sync"
LATENCY_INTERACTIVE_WORKER = "interactive_worker"
LATENCY_BATCH_BACKGROUND = "batch_background"
CorpusValidationMode: TypeAlias = Literal["standard", "caller_owned"]
CorpusSelectionPolicy: TypeAlias = Literal["standard", "chinese_beginner_v1"]


@dataclass(frozen=True)
class CorpusExampleQuery:
    """One corpus example lookup request."""

    terms: tuple[str, ...]
    pos: str
    enabled_source_ids: frozenset[str] | None = None
    max_results: int | None = None
    deadline_monotonic: float = 0.0
    log_prefix: str = "examples"
    log_missing_indexes: bool = False
    validation_mode: CorpusValidationMode = "standard"
    max_results_per_source: int | None = None
    selection_policy: CorpusSelectionPolicy = "standard"
    preserve_script_distinctions: bool = False

    def __post_init__(self) -> None:
        if self.selection_policy not in {"standard", "chinese_beginner_v1"}:
            raise ValueError("unsupported corpus selection policy")
        if self.selection_policy == "chinese_beginner_v1" and (
            self.validation_mode != "standard" or self.max_results_per_source is not None
        ):
            raise ValueError("Beginner selection requires standard validation without source quotas")
        if self.preserve_script_distinctions and self.selection_policy != "chinese_beginner_v1":
            raise ValueError("Script distinctions require Beginner selection")
        if self.validation_mode not in {"standard", "caller_owned"}:
            raise ValueError("unsupported corpus validation mode")
        if (
            self.max_results_per_source is not None
            and not 1 <= self.max_results_per_source <= 100
        ):
            raise ValueError("max_results_per_source must be between 1 and 100")

    def deadline_exceeded(self) -> bool:
        """Return whether the lookup deadline has already elapsed."""

        return bool(self.deadline_monotonic and time.monotonic() >= self.deadline_monotonic)


@dataclass(frozen=True)
class CorpusExampleCandidate:
    """One corpus example candidate plus card-field metadata."""

    text: str
    translation: str
    source: str
    source_id: str
    lookup_term: str
    example_source: str
    example_flag: str
    source_type: str
    latency_class: str
    requires_review_before_auto_apply: bool = False
    ref: str = ""
    score: float = 0.0

@dataclass(frozen=True)
class CorpusSourcePolicy:
    """Static policy for one configured corpus source."""

    source_id: str
    display_label: str
    source_type: str
    latency_class: str
    allowed_in_add_card_auto: bool
    allowed_in_edit_picker: bool
    requires_review_before_auto_apply: bool
    enabled_by_default: bool = True
    index_path: Path | None = None


@dataclass(frozen=True)
class CorpusSourceOption:
    """User-facing source filter option."""

    source_id: str
    label: str


@dataclass(frozen=True)
class CorpusExampleSourceRegistry:
    """Policy registry for configured corpus sources."""

    policies: tuple[CorpusSourcePolicy, ...]

    def policy_for(self, source_id: str) -> CorpusSourcePolicy | None:
        """Return the policy for a source id, when configured."""

        for policy in self.policies:
            if policy.source_id == source_id:
                return policy
        return None

    def source_ids_for_add_card_auto(self) -> frozenset[str]:
        """Return fast, safe sources for automatic add-card examples."""

        return frozenset(
            policy.source_id
            for policy in self.policies
            if policy.enabled_by_default
            and policy.allowed_in_add_card_auto
            and not policy.requires_review_before_auto_apply
            and policy.latency_class == LATENCY_SYNC
        )

    def source_ids_for_edit_filter(self, source_filter: str, *, all_filter: str = "all") -> frozenset[str]:
        """Return source ids selected by an edit/selective source filter."""

        if source_filter == all_filter:
            return frozenset(
                policy.source_id
                for policy in self.policies
                if policy.enabled_by_default and policy.allowed_in_edit_picker
            )
        policy = self.policy_for(source_filter)
        if policy and policy.enabled_by_default and policy.allowed_in_edit_picker:
            return frozenset({policy.source_id})
        return frozenset()

    def edit_source_options(self, *, include_all: bool = True, all_filter: str = "all") -> tuple[CorpusSourceOption, ...]:
        """Return selectable edit/source options."""

        options = [
            CorpusSourceOption(policy.source_id, policy.display_label)
            for policy in self.policies
            if policy.enabled_by_default and policy.allowed_in_edit_picker
        ]
        if include_all:
            return (CorpusSourceOption(all_filter, "All sources"), *options)
        return tuple(options)

    def source_label(self, source_filter: str, *, all_filter: str = "all") -> str:
        """Return the display label for a source filter."""

        if source_filter == all_filter:
            return "All sources"
        policy = self.policy_for(source_filter)
        return policy.display_label if policy else "All sources"


@dataclass(frozen=True)
class CorpusSourceReport:
    """Runtime status for one source during lookup."""

    source_id: str
    source_type: str
    latency_class: str
    status: str
    elapsed_ms: int
    scored_candidates: int = 0
    accepted_candidates: int = 0
    pos_rejected_candidates: int = 0
    duplicate_candidates: int = 0
    missing: bool = False
    skipped: bool = False
    timed_out: bool = False
    error: str = ""
    failure_kind: str = ""
    retryable: bool | None = None
    provider_operation: str = ""
    http_status: int | None = None


@dataclass(frozen=True)
class CorpusExampleLookupResult:
    """Candidates and source reports for a corpus lookup."""

    candidates: tuple[CorpusExampleCandidate, ...]
    source_reports: tuple[CorpusSourceReport, ...]
    release_id: str = ""


class CorpusReleaseIdentityProvider(Protocol):
    """Expose the immutable release identity used by corpus lookups."""

    def current_release_id(self, *, deadline_monotonic: float) -> str:
        """Return the active immutable corpus release identifier."""
        ...


class CorpusExampleLookupProvider(Protocol):
    """Lookup corpus examples through configured corpus sources."""

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        """Return configured source policies."""
        ...

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        """Return candidates plus source reports for one lookup."""
        ...


@dataclass(frozen=True)
class CompositeCorpusExampleLookupProvider:
    """Fan out corpus lookups across provider implementations."""

    providers: tuple[CorpusExampleLookupProvider, ...]

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        """Return deduped policies in provider order."""

        policies: list[CorpusSourcePolicy] = []
        seen: set[str] = set()
        for provider in self.providers:
            for policy in provider.source_policies():
                if policy.source_id in seen:
                    continue
                seen.add(policy.source_id)
                policies.append(policy)
        return tuple(policies)

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        """Return deduped candidates in provider order."""

        candidates: list[CorpusExampleCandidate] = []
        reports: list[CorpusSourceReport] = []
        seen_texts: set[str] = set()
        release_id = ""
        for provider in self.providers:
            if query.deadline_exceeded():
                break
            result = provider.lookup(query)
            if result.release_id:
                if release_id and result.release_id != release_id:
                    raise ValueError(
                        "corpus providers returned conflicting release identities"
                    )
                release_id = result.release_id
            reports.extend(result.source_reports)
            for candidate in result.candidates:
                if candidate.text in seen_texts:
                    continue
                seen_texts.add(candidate.text)
                candidates.append(candidate)
                if query.max_results is not None and len(candidates) >= query.max_results:
                    break
            if query.max_results is not None and len(candidates) >= query.max_results:
                break
        return CorpusExampleLookupResult(tuple(candidates), tuple(reports), release_id)


def source_report_details(report: CorpusSourceReport) -> dict[str, object]:
    """Return a JSON-serializable provider-log payload for one report."""

    return {
        "source": report.source_id,
        "source_type": report.source_type,
        "latency_class": report.latency_class,
        "status": report.status,
        "elapsed_ms": report.elapsed_ms,
        "scored_candidates": report.scored_candidates,
        "accepted_candidates": report.accepted_candidates,
        "pos_rejected_candidates": report.pos_rejected_candidates,
        "duplicate_candidates": report.duplicate_candidates,
        "missing": report.missing,
        "skipped": report.skipped,
        "timed_out": report.timed_out,
        "error": report.error,
        "failure_kind": report.failure_kind,
        "retryable": report.retryable,
        "provider_operation": report.provider_operation,
        "http_status": report.http_status,
    }


__all__ = [
    "LATENCY_BATCH_BACKGROUND",
    "LATENCY_INTERACTIVE_WORKER",
    "LATENCY_SYNC",
    "CompositeCorpusExampleLookupProvider",
    "CorpusExampleCandidate",
    "CorpusExampleLookupProvider",
    "CorpusExampleLookupResult",
    "CorpusExampleQuery",
    "CorpusReleaseIdentityProvider",
    "CorpusExampleSourceRegistry",
    "CorpusSourceOption",
    "CorpusSourcePolicy",
    "CorpusSourceReport",
    "CorpusValidationMode",
    "source_report_details",
]
