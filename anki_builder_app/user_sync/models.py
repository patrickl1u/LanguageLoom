"""Models and errors for queued user-level synchronization."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

SYNCABLE_LANGUAGE_PACK_IDS = frozenset({"chinese", "japanese"})
SYNC_ACTION_TIMEOUT_SECONDS = 600
SYNC_QUEUE_LEASE_SECONDS = SYNC_ACTION_TIMEOUT_SECONDS + 5 * 60
SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS = 45 * 60
SERVER_DOWNLOAD_RECOVERY_LEASE_MARGIN_SECONDS = 15 * 60
SERVER_DOWNLOAD_RECOVERY_LEASE_SECONDS = (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS
    + SERVER_DOWNLOAD_RECOVERY_LEASE_MARGIN_SECONDS
)
FOREGROUND_MEDIA_SYNC_SECONDS = 10
MEDIA_SYNC_SLICE_SECONDS = 60
MEDIA_SYNC_RESUME_DELAY_SECONDS = 15
SYNC_QUEUE_RETRY_BASE_DELAY_SECONDS = 15
SYNC_QUEUE_RETRY_MAX_DELAY_SECONDS = 5 * 60
SYNC_QUEUE_WAIT_RETRY_SECONDS = 15
SERVER_DOWNLOAD_RECOVERY_MAINTENANCE_PREFIX = "maintenance:profile_recovery:"
SERVER_DOWNLOAD_RECOVERY_MAX_COUNT = 2_147_483_647


def ordered_identifier_set_sha256(identifiers: Iterable[str]) -> str:
    """Hash a sorted identifier set without persisting its sensitive members."""

    values = tuple(identifiers)
    if any(
        not isinstance(identifier, str)
        or not identifier.strip()
        or identifier != identifier.strip()
        or len(identifier) > 512
        for identifier in values
    ):
        raise ValueError("server-download recovery identifier set is invalid")
    if len(set(values)) != len(values):
        raise ValueError("server-download recovery identifier set has duplicates")
    canonical = json.dumps(
        sorted(values),
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class AnkiUserSyncLeaseLostError(RuntimeError):
    """Raised when a worker no longer owns a queue job claim."""


class AnkiMutationIntentUnresolvedError(RuntimeError):
    """Block synchronization while an interrupted Anki write is unresolved."""

    kind = "mutation_intent_unresolved"
    retryable = False


class AnkiUserSyncWorkKind(StrEnum):
    """Durable work serialized within its owning physical Anki runtime."""

    ACCOUNT = "account"
    MUTATION_RECOVERY = "mutation_recovery"
    MEDIA = "media"
    SERVER_DOWNLOAD_RECOVERY = "server_download_recovery"


class AnkiUserSyncWaitReason(StrEnum):
    """Why queued synchronization yielded without making sync progress."""

    RUNTIME_BUSY = "runtime_busy"
    MUTATION_RECOVERY_PENDING = "mutation_recovery_pending"


class ServerDownloadRecoveryPhase(StrEnum):
    """Durable phases of a source-preserving destination migration."""

    AUTHORIZED = "authorized"
    DESTINATION_PREPARED = "destination_prepared"
    COLLECTION_DOWNLOADED = "collection_downloaded"
    MEDIA_PENDING = "media_pending"
    COMPLETED = "completed"


class PendingCancellationState(StrEnum):
    """Observed result of cancelling a queued post-write recovery."""

    APPLIED = "applied"
    RUNNING = "running"
    FAILED = "failed"
    SUCCEEDED = "succeeded"
    SUPERSEDED = "superseded"
    MISSING = "missing"


class MutationRecoveryReconciliationState(StrEnum):
    """Authoritative mutation state observed during foreground handoff."""

    PENDING = "pending"
    SYNCHRONIZED = "synchronized"
    MEDIA_PENDING = "media_pending"
    BLOCKED = "blocked"
    REMOTE_STATE_CONFLICT = "remote_state_conflict"
    DISCARDED_BY_SERVER_RECOVERY = "discarded_by_server_recovery"


@dataclass(frozen=True, slots=True)
class ServerDownloadRecoveryRecord:
    """Content-free authorization and checkpoints for one exact migration."""

    sync_job_id: str
    app_user_id: int
    operation_id: str
    discord_user_id: int
    maintenance_owner: str
    account_id: str
    source_runtime_id: str
    destination_runtime_id: str
    destination_pvc_name: str
    profile_name: str
    target_id: str
    deck_name: str
    model_name: str
    source_inventory_sha256: str
    registration_state_sha256: str
    target_snapshot_sha256: str
    authorization_sha256: str
    expected_local_note_count: int
    minimum_authoritative_card_count: int
    phase: ServerDownloadRecoveryPhase
    schema_version: int = 2
    collection_inventory_sha256: str = ""
    collection_note_count: int = 0
    collection_card_count: int = 0
    target_card_count: int = 0
    media_inventory_sha256: str = ""
    referenced_media_count: int = 0
    retrievable_media_count: int = 0
    result_json: str = ""
    last_error_code: str = ""
    last_error_type: str = ""
    created_at: str = ""
    destination_prepared_at: str = ""
    collection_downloaded_at: str = ""
    media_pending_at: str = ""
    completed_at: str = ""
    updated_at: str = ""

    @property
    def runtime_id(self) -> str:
        """Compatibility name for the immutable source runtime."""

        return self.source_runtime_id

    @property
    def request_sha256(self) -> str:
        """Compatibility name for the exact authorization digest."""

        return self.authorization_sha256


@dataclass(frozen=True)
class AnkiUserSyncQueueJob:
    """One queued user-level Anki sync job."""

    id: str
    app_user_id: int
    status: str
    attempts: int
    max_attempts: int
    error_text: str
    profile_count: int
    created_at: str
    updated_at: str
    started_at: str = ""
    finished_at: str = ""
    lease_token: str = ""
    lease_expires_at: str = ""
    work_kind: AnkiUserSyncWorkKind = AnkiUserSyncWorkKind.ACCOUNT
    not_before_at: str = ""


@dataclass(frozen=True, slots=True)
class PendingCancellation:
    """Typed queue state returned when cancellation races another worker."""

    state: PendingCancellationState
    requested_job_id: str
    observed_job: AnkiUserSyncQueueJob | None
    authoritative_job: AnkiUserSyncQueueJob | None
    terminal_error: str = ""


@dataclass(frozen=True, slots=True)
class MutationRecoveryReconciliation:
    """Exact durable recovery result that won a foreground race."""

    state: MutationRecoveryReconciliationState
    sync_job_id: str
    error_code: str = ""
    error_type: str = ""
    error_text: str = ""


@dataclass(frozen=True, slots=True)
class AnkiAccountSyncResult:
    """One account-sync slice and any state exported from the profile."""

    registration_payload_json: str | None
    media_pending: bool = False


@dataclass(frozen=True, slots=True)
class AnkiUserSyncFailure:
    """Structured failure persisted by the durable sync queue."""

    message: str
    error_code: str
    error_type: str
    retryable: bool

    def __post_init__(self) -> None:
        cleaned_message = self.message.strip()
        cleaned_type = self.error_type.strip()
        if not cleaned_message:
            raise ValueError("sync failure message is required")
        if not cleaned_type:
            raise ValueError("sync failure type is required")
        object.__setattr__(self, "message", cleaned_message)
        object.__setattr__(self, "error_code", self.error_code.strip())
        object.__setattr__(self, "error_type", cleaned_type)
