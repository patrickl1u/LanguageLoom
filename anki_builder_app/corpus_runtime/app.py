"""Authenticated internal HTTP API for the shared corpus service."""

from __future__ import annotations

import logging
import secrets
import time
from dataclasses import asdict

from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import JSONResponse

from anki_builder_app.configuration.runtime import AppConfig, load_app_config
from anki_builder_app.content.corpora.example_retrieval import CorpusExampleQuery
from anki_builder_app.content.corpora.hanlp_filter import pos_tag_sentence
from anki_builder_app.content.corpora.index import CorpusSearchSettings
from anki_builder_app.practice.domain.models import PracticeCard

from .contracts import (
    API_PREFIX,
    API_V2_PREFIX,
    CorpusReleasePayload,
    DefinitionEvidencePayload,
    DefinitionEvidenceRequest,
    DefinitionEvidenceResponse,
    ExampleCandidatePayload,
    ExampleLookupRequest,
    ExampleLookupResponse,
    ExampleLookupV2Request,
    ExampleLookupV2Response,
    FrequencyLookupRequest,
    FrequencyLookupResponse,
    HealthResponse,
    PracticeCardPayload,
    ReadingContextCandidatePayload,
    ReadingContextRequest,
    ReadingContextResponse,
    ReadingContextsRequest,
    ReadingContextsResponse,
    SourceReportPayload,
)
from .release import CorpusReleaseCatalog, CorpusReleaseUnavailableError
from .service import (
    CorpusQueryService,
    CorpusQuerySettings,
    CorpusServiceBusyError,
    CorpusServiceDeadlineExceededError,
)


CORPUS_HANLP_PREWARM_PROBE = "\u6211\u5728\u94f6\u884c\u5de5\u4f5c\u3002"


def create_service(config: AppConfig) -> CorpusQueryService:
    """Create the local query owner from bootstrap configuration."""

    corpus = config.corpus
    practice_context = config.practice.reading_context
    return CorpusQueryService(
        release_catalog=CorpusReleaseCatalog(corpus.data_dir),
        settings=CorpusQuerySettings(
            search=_corpus_search_settings(config),
            candidate_limit=config.corpus_service.example_candidate_limit,
            reading_before=practice_context.before,
            reading_after=practice_context.after,
        ),
        max_active=config.corpus_service.max_active,
        max_pending=config.corpus_service.max_pending,
        queue_timeout_seconds=config.corpus_service.queue_timeout_seconds,
    )


def create_app(
    service: CorpusQueryService | None = None,
    *,
    auth_token: str | None = None,
    previous_auth_token: str | None = None,
) -> FastAPI:
    """Create the authenticated internal corpus application."""

    if service is None:
        config = load_app_config()
        service = create_service(config)
        auth_token = config.corpus_service.auth_token
        previous_auth_token = config.corpus_service.previous_auth_token
    token = str(auth_token or "")
    if not _is_bearer_credential_text(token):
        raise ValueError(
            "CORPUS_SERVICE_AUTH_TOKEN must contain only printable non-whitespace ASCII"
        )
    if len(token) < 32:
        raise ValueError("CORPUS_SERVICE_AUTH_TOKEN must be at least 32 characters")
    previous_token = str(previous_auth_token or "")
    if not _is_bearer_credential_text(previous_token):
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must contain only printable "
            "non-whitespace ASCII"
        )
    if previous_token and len(previous_token) < 32:
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must be at least 32 characters"
        )
    if previous_token and secrets.compare_digest(previous_token, token):
        raise ValueError(
            "CORPUS_SERVICE_AUTH_PREVIOUS_TOKEN must differ from "
            "CORPUS_SERVICE_AUTH_TOKEN"
        )

    app = FastAPI(title="Anki Builder Corpus", docs_url=None, redoc_url=None)

    def authorize(authorization: str | None = Header(default=None)) -> None:
        _authorize_bearer(
            authorization,
            token,
            previous_token=previous_token or None,
        )

    @app.exception_handler(CorpusServiceBusyError)
    async def busy_handler(
        _request: object,
        exc: CorpusServiceBusyError,
    ) -> JSONResponse:
        return _error_response(status.HTTP_429_TOO_MANY_REQUESTS, str(exc))

    @app.exception_handler(CorpusReleaseUnavailableError)
    async def unavailable_handler(
        _request: object,
        exc: CorpusReleaseUnavailableError,
    ) -> JSONResponse:
        return _error_response(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc))

    @app.exception_handler(CorpusServiceDeadlineExceededError)
    async def deadline_handler(
        _request: object,
        exc: CorpusServiceDeadlineExceededError,
    ) -> JSONResponse:
        return _error_response(status.HTTP_504_GATEWAY_TIMEOUT, str(exc))

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return _health_response(service, status_value="ok")

    @app.get("/ready", response_model=HealthResponse)
    def readiness() -> HealthResponse:
        response = _health_response(service, status_value="ready")
        if not response.release.available:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=response.release.error or "corpus release is unavailable",
            )
        return response

    @app.post(
        f"{API_PREFIX}/examples/lookup",
        response_model=ExampleLookupResponse,
        dependencies=[Depends(authorize)],
    )
    def example_lookup(payload: ExampleLookupRequest) -> ExampleLookupResponse:
        result = service.example_lookup(
            CorpusExampleQuery(
                terms=tuple(payload.terms),
                pos=payload.pos,
                enabled_source_ids=(
                    frozenset(payload.enabled_source_ids)
                    if payload.enabled_source_ids is not None
                    else None
                ),
                max_results=payload.max_results,
                deadline_monotonic=(
                    time.monotonic() + payload.timeout_seconds
                    if payload.timeout_seconds is not None
                    else 0.0
                ),
                log_prefix=payload.log_prefix,
                log_missing_indexes=payload.log_missing_indexes,
            )
        )
        return ExampleLookupResponse(
            candidates=[
                ExampleCandidatePayload.model_validate(asdict(item))
                for item in result.candidates
            ],
            source_reports=[
                SourceReportPayload.model_validate(asdict(item))
                for item in result.source_reports
            ],
        )

    @app.post(
        f"{API_V2_PREFIX}/examples/lookup",
        response_model=ExampleLookupV2Response,
        dependencies=[Depends(authorize)],
    )
    def example_lookup_v2(payload: ExampleLookupV2Request) -> ExampleLookupV2Response:
        result = service.example_lookup(
            CorpusExampleQuery(
                terms=tuple(payload.terms),
                pos=payload.pos,
                enabled_source_ids=(
                    frozenset(payload.enabled_source_ids)
                    if payload.enabled_source_ids is not None
                    else None
                ),
                max_results=payload.max_results,
                deadline_monotonic=(
                    time.monotonic() + payload.timeout_seconds
                    if payload.timeout_seconds is not None
                    else 0.0
                ),
                log_prefix=payload.log_prefix,
                log_missing_indexes=payload.log_missing_indexes,
                validation_mode=payload.validation_mode,
                max_results_per_source=payload.max_results_per_source,
                selection_policy=payload.selection_policy,
                preserve_script_distinctions=payload.preserve_script_distinctions,
            )
        )
        return ExampleLookupV2Response(
            candidates=[
                ExampleCandidatePayload.model_validate(asdict(item))
                for item in result.candidates
            ],
            source_reports=[
                SourceReportPayload.model_validate(asdict(item))
                for item in result.source_reports
            ],
            release_id=result.release_id,
        )

    @app.post(
        f"{API_PREFIX}/frequencies",
        response_model=FrequencyLookupResponse,
        dependencies=[Depends(authorize)],
    )
    def frequencies(payload: FrequencyLookupRequest) -> FrequencyLookupResponse:
        result = service.frequencies(
            payload.terms,
            deadline_monotonic=(
                time.monotonic() + payload.timeout_seconds
                if payload.timeout_seconds is not None else None
            ),
        )
        return FrequencyLookupResponse(
            counts=result.counts,
            unavailable_reason=result.unavailable_reason,
        )

    @app.post(
        f"{API_PREFIX}/reading/context",
        response_model=ReadingContextResponse,
        dependencies=[Depends(authorize)],
    )
    def reading_context(payload: ReadingContextRequest) -> ReadingContextResponse:
        return ReadingContextResponse(
            context=service.reading_context(_practice_card(payload.card))
        )

    @app.post(
        f"{API_PREFIX}/reading/contexts",
        response_model=ReadingContextsResponse,
        dependencies=[Depends(authorize)],
    )
    def reading_contexts(payload: ReadingContextsRequest) -> ReadingContextsResponse:
        return ReadingContextsResponse(
            contexts=[
                ReadingContextCandidatePayload(
                    source=source,
                    ref=ref,
                    anchor=anchor,
                    passage=passage,
                )
                for source, ref, anchor, passage in service.reading_contexts(
                    _practice_card(payload.card),
                    limit=payload.limit,
                )
            ]
        )

    @app.post(
        f"{API_PREFIX}/definitions/evidence",
        response_model=DefinitionEvidenceResponse,
        dependencies=[Depends(authorize)],
    )
    def definition_evidence(
        payload: DefinitionEvidenceRequest,
    ) -> DefinitionEvidenceResponse:
        return DefinitionEvidenceResponse(
            evidence=[
                DefinitionEvidencePayload.model_validate(asdict(item))
                for item in service.definition_evidence(
                    payload.terms,
                    limit=payload.limit,
                    candidate_limit=payload.candidate_limit,
                )
            ]
        )

    return app


def _corpus_search_settings(config: AppConfig) -> CorpusSearchSettings:
    corpus = config.corpus
    return CorpusSearchSettings(
        candidate_limit=corpus.candidate_limit,
        query_timeout_seconds=corpus.query_timeout_seconds,
        parallelism=corpus.parallelism,
        debug=corpus.debug,
    )


def _practice_card(payload: PracticeCardPayload) -> PracticeCard:
    values = payload.model_dump()
    values["alt_forms"] = tuple(values["alt_forms"])
    return PracticeCard(**values)


def _health_response(
    service: CorpusQueryService,
    *,
    status_value: str,
) -> HealthResponse:
    active, pending, release = service.health()
    return HealthResponse(
        status=status_value,
        active_requests=active,
        pending_requests=pending,
        credential_overlap_supported=True,
        release=CorpusReleasePayload(
            available=release.available,
            release_id=release.release_id,
            created_at=release.created_at,
            total_bytes=release.total_bytes,
            files=list(release.files),
            error=release.error,
        ),
    )


def _error_response(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def _authorize_bearer(
    authorization: str | None,
    expected_token: str,
    *,
    previous_token: str | None = None,
) -> None:
    scheme, _, credential = str(authorization or "").partition(" ")
    matches = [secrets.compare_digest(credential, expected_token)]
    if previous_token is not None:
        matches.append(secrets.compare_digest(credential, previous_token))
    if scheme.casefold() != "bearer" or not any(matches):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid corpus service credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _is_bearer_credential_text(value: str) -> bool:
    return value.isascii() and all(
        0x21 <= ord(character) <= 0x7E for character in value
    )


def prewarm_corpus_hanlp() -> int:
    """Load and exercise the server-owned POS analyzer before readiness."""

    started = time.monotonic()
    tagged = pos_tag_sentence(CORPUS_HANLP_PREWARM_PROBE)
    if not tagged:
        raise RuntimeError("corpus HanLP failed its startup probe")
    elapsed_ms = int((time.monotonic() - started) * 1_000)
    print(f"Corpus HanLP prewarm complete: elapsed_ms={elapsed_ms}")
    return elapsed_ms


def main() -> None:
    """Run the internal shared corpus service."""

    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = load_app_config()
    service = create_service(config)
    prewarm_corpus_hanlp()
    uvicorn.run(
        create_app(
            service,
            auth_token=config.corpus_service.auth_token,
            previous_auth_token=config.corpus_service.previous_auth_token,
        ),
        host=config.corpus_service.bind_host,
        port=config.corpus_service.port,
        access_log=False,
        log_config=None,
    )


if __name__ == "__main__":
    main()
