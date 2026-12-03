"""Content-free progress and private worker claims for audio refresh."""

from __future__ import annotations

import re

from dataclasses import dataclass, field
from typing import Literal, cast


AudioRefreshState = Literal[
    "queued", "running", "waiting_sync", "completed", "completed_with_errors",
    "cancel_requested", "cancelled", "blocked",
]
AudioGenerationState = Literal[
    "pending", "running", "completed", "failed", "preserved", "uncertain", "cancelled",
]
AudioRefreshSyncState = Literal[
    "not_required", "pending", "media_pending", "synchronized", "blocked",
    "remote_state_conflict", "unknown", "discarded_by_server_recovery",
]

ACTIVE_REFRESH_STATES = frozenset({
    "queued", "running", "waiting_sync", "cancel_requested", "blocked",
})
AUDIO_REFRESH_LEASE_SECONDS = 900


def audio_refresh_sync_state(value: str) -> AudioRefreshSyncState:
    """Normalize canonical sync receipts into the content-free progress states."""

    if value == "media_failed":
        return "blocked"
    if value == "not_requested":
        return "not_required"
    if value in {
        "not_required", "pending", "media_pending", "synchronized", "blocked",
        "remote_state_conflict", "unknown", "discarded_by_server_recovery",
    }:
        return cast(AudioRefreshSyncState, value)
    return "unknown"


class AudioRefreshLeaseLostError(RuntimeError):
    """A worker no longer owns the right to advance this quantum."""


class AudioRefreshStoppedError(RuntimeError):
    """Cancellation or changed ownership/settings prohibits another write."""


class StaleAudioRefreshRequestError(ValueError):
    """The reviewed settings or target changed before confirmation."""


@dataclass(frozen=True, slots=True)
class AudioRefreshCounts:
    """Clip counts, deliberately independent from the note inventory size."""

    updated: int = 0
    current: int = 0
    preserved: int = 0
    failed: int = 0

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 0 for value in (
            self.updated, self.current, self.preserved, self.failed,
        )):
            raise ValueError("audio refresh counts must be nonnegative integers")


@dataclass(frozen=True, slots=True)
class AudioRefreshSnapshot:
    """Reviewed canonical ownership, target, and selected voice; no credentials."""

    app_user_id: int
    profile_id: str
    account_id: str
    runtime_id: str
    anki_profile_name: str
    deck_name: str
    model_name: str
    card_template_id: str
    voice_id: str
    settings_revision: int
    language_pack_id: str = "chinese"

    def __post_init__(self) -> None:
        if type(self.app_user_id) is not int or self.app_user_id <= 0:
            raise ValueError("audio refresh requires a canonical owner")
        if type(self.settings_revision) is not int or self.settings_revision < 0:
            raise ValueError("audio refresh settings revision is invalid")
        if self.language_pack_id != "chinese":
            raise ValueError("audio refresh currently supports Chinese profiles")
        for value in (
            self.profile_id, self.account_id, self.runtime_id, self.anki_profile_name,
            self.deck_name, self.model_name, self.card_template_id, self.voice_id,
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("audio refresh snapshot is incomplete")


@dataclass(frozen=True, slots=True)
class AudioRefreshJob:
    """Safe progress DTO; never contains a lease, note content, or credentials."""

    id: str
    snapshot: AudioRefreshSnapshot
    state: AudioRefreshState
    generation_state: AudioGenerationState
    sync_state: AudioRefreshSyncState
    counts: AudioRefreshCounts
    total_notes: int | None
    processed_notes: int
    cancel_requested: bool
    reason_code: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class AudioRefreshClaim:
    """Private worker capability; never serialize this into progress responses."""

    job: AudioRefreshJob
    lease_token: str = field(repr=False)
    lease_expires_at: str


@dataclass(frozen=True, slots=True)
class AudioRefreshItem:
    """One durable note unit, including a stable mutation identity before writes."""

    job_id: str
    note_id: int
    generation_state: AudioGenerationState
    sync_state: AudioRefreshSyncState
    counts: AudioRefreshCounts
    mutation_id: str = ""
    sync_job_id: str = ""
    reason_code: str = ""
    attempts: int = 0


@dataclass(frozen=True, slots=True)
class AudioRefreshItemResult:
    """The observed outcome of one note quantum."""

    counts: AudioRefreshCounts = field(default_factory=AudioRefreshCounts)
    generation_state: AudioGenerationState = "completed"
    sync_state: AudioRefreshSyncState = "not_required"
    mutation_id: str = ""
    sync_job_id: str = ""
    reason_code: str = ""

    def __post_init__(self) -> None:
        if self.generation_state not in {"completed", "failed", "preserved", "uncertain"}:
            raise ValueError("audio refresh item result must describe completed work")
        if self.sync_state not in {
            "not_required", "pending", "media_pending", "synchronized", "blocked",
            "remote_state_conflict", "unknown", "discarded_by_server_recovery",
        }:
            raise ValueError("audio refresh synchronization state is invalid")
        if self.sync_state in {"pending", "media_pending", "synchronized"} and not self.mutation_id:
            raise ValueError("audio refresh sync progress requires a mutation identity")
        if self.reason_code and (
            len(self.reason_code) > 80
            or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in self.reason_code)
        ):
            raise ValueError("audio refresh reason must be a bounded content-free code")


@dataclass(frozen=True, slots=True)
class AudioRecording:
    origin: Literal["generated", "manual", "imported"]
    recipe_id: str
    voice_id: str
    field_sha256: str
    media_sha256: str
    request_sha256: str
    mutation_id: str

    def __post_init__(self) -> None:
        if self.origin not in {"generated", "manual", "imported"}:
            raise ValueError("unsupported audio recording origin")
        for value in (self.field_sha256, self.media_sha256):
            if re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise ValueError("audio recording digest is invalid")
        if not self.mutation_id.strip():
            raise ValueError("audio recording requires a confirmed mutation identity")
        if self.origin == "generated" and (
            re.fullmatch(r"[0-9a-f]{64}", self.request_sha256) is None
            or not self.recipe_id
            or len(self.recipe_id) > 128
            or not self.voice_id
            or len(self.voice_id) > 128
        ):
            raise ValueError("generated audio provenance is incomplete")
