"""Versioned wire contracts for the internal corpus service."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


API_PREFIX = "/v1"
API_V2_PREFIX = "/v2"


class StrictModel(BaseModel):
    """Reject unknown fields so client/server drift fails explicitly."""

    model_config = ConfigDict(extra="forbid")


class ExampleLookupRequest(StrictModel):
    terms: list[str] = Field(max_length=100)
    pos: str = Field(max_length=100)
    enabled_source_ids: list[str] | None = Field(default=None, max_length=20)
    max_results: int | None = Field(default=None, ge=1, le=100)
    timeout_seconds: float | None = Field(default=None, gt=0, le=60)
    log_prefix: str = Field(default="examples", min_length=1, max_length=100)
    log_missing_indexes: bool = False


class ExampleLookupV2Request(StrictModel):
    terms: list[str] = Field(max_length=100)
    pos: str = Field(max_length=100)
    enabled_source_ids: list[str] | None = Field(default=None, max_length=20)
    max_results: int | None = Field(default=None, ge=1, le=100)
    timeout_seconds: float | None = Field(default=None, gt=0, le=60)
    log_prefix: str = Field(default="examples", min_length=1, max_length=100)
    log_missing_indexes: bool = False
    validation_mode: Literal["standard", "caller_owned"] = "standard"
    max_results_per_source: int | None = Field(default=None, ge=1, le=100)
    selection_policy: Literal["standard", "chinese_beginner_v1"] = Field(
        default="standard", exclude_if=lambda value: value == "standard",
    )

    preserve_script_distinctions: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def beginner_requires_standard_validation(self) -> ExampleLookupV2Request:
        if self.selection_policy == "chinese_beginner_v1" and (
            self.validation_mode != "standard" or self.max_results_per_source is not None
        ):
            raise ValueError("Beginner selection requires standard validation without source quotas")
        if self.preserve_script_distinctions and self.selection_policy != "chinese_beginner_v1":
            raise ValueError("Script distinctions require Beginner selection")
        return self


class ExampleCandidatePayload(StrictModel):
    text: str
    translation: str
    source: str
    source_id: str
    lookup_term: str
    example_source: str
    example_flag: str
    source_type: str
    latency_class: str
    requires_review_before_auto_apply: bool
    ref: str
    score: float


class SourceReportPayload(StrictModel):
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


class ExampleLookupResponse(StrictModel):
    candidates: list[ExampleCandidatePayload]
    source_reports: list[SourceReportPayload]


class ExampleLookupV2Response(StrictModel):
    candidates: list[ExampleCandidatePayload]
    source_reports: list[SourceReportPayload]
    release_id: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class FrequencyLookupRequest(StrictModel):
    terms: list[str] = Field(max_length=10_000)
    timeout_seconds: float | None = Field(
        default=None, gt=0, le=60, allow_inf_nan=False,
        exclude_if=lambda value: value is None,
    )


class FrequencyLookupResponse(StrictModel):
    counts: dict[str, int]
    unavailable_reason: str = ""


class PracticeCardPayload(StrictModel):
    note_id: int
    note_key: str
    traditional: str
    simplified: str
    pos: str
    pinyin: str
    definition_html: str
    definition_text: str
    example_html: str
    example_text: str
    alt_forms: list[str]
    fields: dict[str, str]


class ReadingContextRequest(StrictModel):
    card: PracticeCardPayload


class ReadingContextResponse(StrictModel):
    context: str | None


class ReadingContextsRequest(StrictModel):
    card: PracticeCardPayload
    limit: int = Field(default=5, ge=1, le=25)


class ReadingContextCandidatePayload(StrictModel):
    source: str
    ref: str
    anchor: str
    passage: str


class ReadingContextsResponse(StrictModel):
    contexts: list[ReadingContextCandidatePayload]


class DefinitionEvidenceRequest(StrictModel):
    terms: list[str] = Field(max_length=100)
    limit: int = Field(ge=1, le=50)
    candidate_limit: int = Field(ge=1, le=1_000_000)


class DefinitionEvidencePayload(StrictModel):
    index: int
    lookup_term: str
    zh: str
    translation: str
    source: str
    source_id: str
    ref: str
    score: float
    example_source: str
    example_flag: str


class DefinitionEvidenceResponse(StrictModel):
    evidence: list[DefinitionEvidencePayload]


class CorpusReleasePayload(StrictModel):
    available: bool
    release_id: str = ""
    created_at: str = ""
    total_bytes: int = 0
    files: list[str] = Field(default_factory=list)
    error: str = ""


class HealthResponse(StrictModel):
    status: str
    active_requests: int
    pending_requests: int
    credential_overlap_supported: bool
    release: CorpusReleasePayload


__all__ = [
    "API_PREFIX",
    "API_V2_PREFIX",
    "CorpusReleasePayload",
    "DefinitionEvidencePayload",
    "DefinitionEvidenceRequest",
    "DefinitionEvidenceResponse",
    "ExampleCandidatePayload",
    "ExampleLookupRequest",
    "ExampleLookupResponse",
    "ExampleLookupV2Request",
    "ExampleLookupV2Response",
    "FrequencyLookupRequest",
    "FrequencyLookupResponse",
    "HealthResponse",
    "PracticeCardPayload",
    "ReadingContextCandidatePayload",
    "ReadingContextRequest",
    "ReadingContextResponse",
    "ReadingContextsRequest",
    "ReadingContextsResponse",
    "SourceReportPayload",
]
