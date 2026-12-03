"""HTTP adapters for the shared corpus domain ports."""

from __future__ import annotations

import time
from dataclasses import asdict
from collections.abc import Iterable, Sequence
from typing import TypeVar

from pydantic import BaseModel

from anki_builder_app.content.corpora.example_retrieval import (
    CorpusExampleCandidate,
    CorpusExampleLookupResult,
    CorpusExampleQuery,
    CorpusSourcePolicy,
    CorpusSourceReport,
)
from anki_builder_app.content.corpora.indexed_examples import (
    configured_active_corpus_source_policies,
)
from anki_builder_app.content.definition_lookup import DefinitionEvidenceSentence
from anki_builder_app.deck_content.positioning import FrequencyLookupResult
from anki_builder_app.external.calls import (
    ExternalCallError,
    ExternalCallFailureKind,
)
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.practice.domain.models import PracticeCard

from .contracts import (
    API_PREFIX,
    API_V2_PREFIX,
    DefinitionEvidenceRequest,
    DefinitionEvidenceResponse,
    ExampleLookupRequest,
    ExampleLookupResponse,
    ExampleLookupV2Request,
    ExampleLookupV2Response,
    FrequencyLookupRequest,
    FrequencyLookupResponse,
    HealthResponse,
    PracticeCardPayload,
    ReadingContextRequest,
    ReadingContextResponse,
    ReadingContextsRequest,
    ReadingContextsResponse,
)


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class CorpusServiceClient:
    """One typed client implementing all shared corpus lookup ports."""

    def __init__(
        self,
        *,
        base_url: str,
        auth_token: str,
        timeout_seconds: float,
        http_client: ExternalHttpClient,
    ) -> None:
        cleaned_url = base_url.rstrip("/")
        if not cleaned_url:
            raise ValueError("corpus service base URL is required")
        if timeout_seconds <= 0:
            raise ValueError("corpus service timeout must be positive")
        self.base_url = cleaned_url
        self.auth_token = auth_token
        self.timeout_seconds = timeout_seconds
        self.http_client = http_client
        self._policies = configured_active_corpus_source_policies()

    def source_policies(self) -> tuple[CorpusSourcePolicy, ...]:
        """Return the stable active-release source policy."""

        return self._policies

    def current_release_id(self, *, deadline_monotonic: float) -> str:
        """Return the active immutable corpus release identifier."""

        if deadline_monotonic and time.monotonic() >= deadline_monotonic:
            raise TimeoutError("corpus release identity deadline exceeded")
        response = self._request(
            method="GET",
            path="/ready",
            response_model=HealthResponse,
            operation="release_identity",
            deadline_monotonic=(deadline_monotonic or None),
        )
        if not response.release.available or not response.release.release_id:
            raise RuntimeError("corpus service has no active release")
        return response.release.release_id

    def lookup(self, query: CorpusExampleQuery) -> CorpusExampleLookupResult:
        """Retrieve indexed examples while degrading transport failures explicitly."""

        beginner = query.selection_policy == "chinese_beginner_v1"
        started_at = time.perf_counter() if beginner else 0.0
        if query.deadline_exceeded():
            return CorpusExampleLookupResult(
                (),
                self._failure_reports(
                    query, TimeoutError("corpus lookup deadline exceeded")
                ),
            )
        try:
            remaining: float | None
            if beginner:
                remaining = self.timeout_seconds
                if query.deadline_monotonic:
                    remaining = min(
                        remaining, query.deadline_monotonic - time.monotonic()
                    )
                if remaining <= 0:
                    raise TimeoutError("corpus lookup deadline exceeded")
                # Beginner validation may consume its entire work budget. Leave
                # response headroom inside the existing transport/caller limit;
                # sending that full limit makes useful partial results arrive late.
                remaining = min(60.0, remaining - min(1.0, remaining * 0.1))
            else:
                remaining = _remaining_seconds(query.deadline_monotonic)
            if (
                query.validation_mode == "caller_owned"
                or query.max_results_per_source is not None
                or query.selection_policy != "standard"
            ):
                response: ExampleLookupResponse | ExampleLookupV2Response = self._post(
                    path=f"{API_V2_PREFIX}/examples/lookup",
                    payload=ExampleLookupV2Request(
                        terms=list(query.terms),
                        pos=query.pos,
                        enabled_source_ids=(
                            sorted(query.enabled_source_ids)
                            if query.enabled_source_ids is not None
                            else None
                        ),
                        max_results=query.max_results,
                        timeout_seconds=remaining,
                        log_prefix=query.log_prefix,
                        log_missing_indexes=query.log_missing_indexes,
                        validation_mode=query.validation_mode,
                        max_results_per_source=query.max_results_per_source,
                        selection_policy=query.selection_policy,
                        preserve_script_distinctions=query.preserve_script_distinctions,
                    ),
                    response_model=ExampleLookupV2Response,
                    operation="example_lookup_v2",
                    deadline_monotonic=(query.deadline_monotonic or None),
                )
                release_id = response.release_id
            else:
                response = self._post(
                    path=f"{API_PREFIX}/examples/lookup",
                    payload=ExampleLookupRequest(
                        terms=list(query.terms),
                        pos=query.pos,
                        enabled_source_ids=(
                            sorted(query.enabled_source_ids)
                            if query.enabled_source_ids is not None
                            else None
                        ),
                        max_results=query.max_results,
                        timeout_seconds=remaining,
                        log_prefix=query.log_prefix,
                        log_missing_indexes=query.log_missing_indexes,
                    ),
                    response_model=ExampleLookupResponse,
                    operation="example_lookup",
                    deadline_monotonic=(query.deadline_monotonic or None),
                )
                release_id = ""
        except Exception as exc:
            return CorpusExampleLookupResult(
                (),
                self._failure_reports(
                    query,
                    exc,
                    elapsed_ms=(
                        max(0, int((time.perf_counter() - started_at) * 1000))
                        if beginner else 0
                    ),
                ),
            )
        return CorpusExampleLookupResult(
            candidates=tuple(
                CorpusExampleCandidate(**candidate.model_dump())
                for candidate in response.candidates
            ),
            source_reports=tuple(
                CorpusSourceReport(**report.model_dump())
                for report in response.source_reports
            ),
            release_id=release_id,
        )

    def frequencies(
        self, terms: Iterable[str], *, deadline_monotonic: float | None = None
    ) -> FrequencyLookupResult:
        """Return word frequencies or an explicit service failure reason."""

        unique_terms = sorted({term for term in terms if term})
        if not unique_terms:
            return FrequencyLookupResult(counts={})
        remaining = (
            min(60.0, self.timeout_seconds, deadline_monotonic - time.monotonic())
            if deadline_monotonic is not None else None
        )
        if remaining is not None and remaining <= 0:
            return FrequencyLookupResult(counts={}, unavailable_reason="frequency deadline exceeded")
        try:
            response = self._post(
                path=f"{API_PREFIX}/frequencies",
                payload=FrequencyLookupRequest(terms=unique_terms, timeout_seconds=remaining),
                response_model=FrequencyLookupResponse,
                operation="frequency_lookup",
                deadline_monotonic=deadline_monotonic,
            )
        except Exception as exc:
            return FrequencyLookupResult(
                counts={},
                unavailable_reason=f"corpus frequency service unavailable: {exc}",
            )
        return FrequencyLookupResult(
            counts=response.counts,
            unavailable_reason=response.unavailable_reason,
        )

    def context_for_card(self, card: PracticeCard) -> str | None:
        """Return one practice passage, or no context when service is unavailable."""

        try:
            response = self._post(
                path=f"{API_PREFIX}/reading/context",
                payload=ReadingContextRequest(card=_practice_card_payload(card)),
                response_model=ReadingContextResponse,
                operation="reading_context",
            )
        except Exception:
            return None
        return response.context

    def contexts_for_card(
        self,
        card: PracticeCard,
        limit: int = 5,
    ) -> list[tuple[str, str, str, str]]:
        """Return practice passage candidates, or none when unavailable."""

        try:
            response = self._post(
                path=f"{API_PREFIX}/reading/contexts",
                payload=ReadingContextsRequest(
                    card=_practice_card_payload(card),
                    limit=limit,
                ),
                response_model=ReadingContextsResponse,
                operation="reading_contexts",
            )
        except Exception:
            return []
        return [
            (item.source, item.ref, item.anchor, item.passage)
            for item in response.contexts
        ]

    def collect(
        self,
        terms: Sequence[str],
        *,
        limit: int,
        candidate_limit: int,
    ) -> tuple[DefinitionEvidenceSentence, ...]:
        """Retrieve exact zhwiki evidence for local definition synthesis."""

        response = self._post(
            path=f"{API_PREFIX}/definitions/evidence",
            payload=DefinitionEvidenceRequest(
                terms=list(terms),
                limit=limit,
                candidate_limit=candidate_limit,
            ),
            response_model=DefinitionEvidenceResponse,
            operation="definition_evidence",
        )
        return tuple(
            DefinitionEvidenceSentence(**item.model_dump())
            for item in response.evidence
        )

    def _post(
        self,
        *,
        path: str,
        payload: BaseModel,
        response_model: type[ResponseModel],
        operation: str,
        deadline_monotonic: float | None = None,
    ) -> ResponseModel:
        return self._request(
            method="POST",
            path=path,
            response_model=response_model,
            operation=operation,
            payload=payload,
            deadline_monotonic=deadline_monotonic,
        )

    def _request(
        self,
        *,
        method: str,
        path: str,
        response_model: type[ResponseModel],
        operation: str,
        payload: BaseModel | None = None,
        deadline_monotonic: float | None = None,
    ) -> ResponseModel:
        headers = {
            "Authorization": f"Bearer {self.auth_token}",
            "Content-Type": "application/json",
        }
        response = self.http_client.execute(
            ExternalHttpRequest(
                provider_id="corpus_service",
                operation=operation,
                method=method,
                url=f"{self.base_url}{path}",
                timeout_seconds=self.timeout_seconds,
                deadline_monotonic=deadline_monotonic,
                accepted_statuses=frozenset({200}),
                headers=headers,
                json_body=(
                    payload.model_dump(mode="json")
                    if payload is not None
                    else None
                ),
            )
        )
        try:
            return response_model.model_validate(response.json())
        except Exception as exc:
            raise ValueError(
                f"corpus service returned an invalid {operation} response"
            ) from exc

    def _failure_reports(
        self,
        query: CorpusExampleQuery,
        exc: Exception,
        *,
        elapsed_ms: int = 0,
    ) -> tuple[CorpusSourceReport, ...]:
        enabled = query.enabled_source_ids
        timed_out = (
            isinstance(exc, TimeoutError)
            or isinstance(exc, ExternalCallError)
            and (
                exc.kind
                in {
                    ExternalCallFailureKind.CANCELLED,
                    ExternalCallFailureKind.TIMEOUT,
                }
                or exc.status_code == 504
            )
        )
        failure_kind = (
            "timeout"
            if timed_out
            else exc.kind.value
            if isinstance(exc, ExternalCallError)
            else "internal"
        )
        retryable = exc.retryable if isinstance(exc, ExternalCallError) else False
        http_status = exc.status_code if isinstance(exc, ExternalCallError) else None
        return tuple(
            CorpusSourceReport(
                source_id=policy.source_id,
                source_type=policy.source_type,
                latency_class=policy.latency_class,
                status="timeout" if timed_out else "service_unavailable",
                elapsed_ms=elapsed_ms,
                skipped=True,
                timed_out=timed_out,
                error=str(exc),
                failure_kind=failure_kind,
                retryable=retryable,
                provider_operation=(
                    "example_lookup_v2"
                    if query.selection_policy == "chinese_beginner_v1"
                    else "example_lookup"
                ),
                http_status=http_status,
            )
            for policy in self._policies
            if enabled is None or policy.source_id in enabled
        )


def _practice_card_payload(card: PracticeCard) -> PracticeCardPayload:
    return PracticeCardPayload.model_validate(asdict(card))


def _remaining_seconds(deadline_monotonic: float) -> float | None:
    if not deadline_monotonic:
        return None
    return max(0.001, deadline_monotonic - time.monotonic())


__all__ = ["CorpusServiceClient"]
