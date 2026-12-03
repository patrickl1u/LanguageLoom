"""Runtime-session values shared by gateway clients and servers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Any


GATEWAY_RESERVED_SYNC_ACTIONS = frozenset(
    {
        "sync",
        "ankiBuilderSync",
        "ankiBuilderFullDownload",
        "ankiBuilderFullUpload",
        "ankiBuilderSyncStart",
        "ankiBuilderMediaSyncStart",
        "ankiBuilderFullDownloadStart",
        "ankiBuilderServerDownloadCollectionStart",
        "ankiBuilderServerDownloadMediaStart",
        "ankiBuilderServerDownloadMediaReset",
        "ankiBuilderFullUploadStart",
        "ankiBuilderSyncCurrent",
        "ankiBuilderSyncStatus",
        "ankiBuilderSyncAbort",
    }
)

GATEWAY_RESERVED_SHUTDOWN_ACTIONS = frozenset(
    {
        "ankiBuilderBeginDrain",
    }
)

GATEWAY_READ_ONLY_ACTIONS = frozenset(
    {
        "areSuspended",
        "cardsInfo",
        "deckNames",
        "deckNamesAndIds",
        "findCards",
        "findNotes",
        "getDeckConfig",
        "getMediaFilesNames",
        "modelFieldNames",
        "modelNames",
        "modelStyling",
        "modelTemplates",
        "notesInfo",
        "retrieveMediaFile",
        "version",
    }
)

SERVER_DOWNLOAD_COLLECTION_SYNC_OUTPUT_KEYS = frozenset(
    {
        "collection_blocked_upload_request_count",
        "collection_download_request_count",
        "collection_transport_transcript_sha256",
        "collection_upload_request_count",
        "download_only_transport",
        "full_download_completed",
        "ordinary_sync",
        "upload",
    }
)
SERVER_DOWNLOAD_COLLECTION_TRANSPORT = "loopback-collection-route-allowlist-v1"
SERVER_DOWNLOAD_MEDIA_SYNC_OUTPUT_KEYS = frozenset(
    {
        "download_only_transport",
        "local_media_empty_before_sync",
        "local_media_reset",
        "local_pending_upload_count",
        "media_begin_request_count",
        "media_blocked_upload_request_count",
        "media_changes_request_count",
        "media_download_completed",
        "media_download_request_count",
        "media_sanity_request_count",
        "media_transport_transcript_sha256",
        "media_upload_request_count",
        "ordinary_sync",
        "terminal_media_progress",
        "upload",
    }
)
SERVER_DOWNLOAD_MEDIA_TRANSPORT = "loopback-media-route-allowlist-v1"

ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME = "anki_user_sync_account"
ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME = "anki_user_sync_mutation_recovery"
ANKI_USER_SYNC_MEDIA_OPERATION_NAME = "anki_user_sync_media"
ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME = "anki_server_download_recovery"
ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME = (
    "anki_server_download_recovery_verify"
)


class AnkiOperationPriority(IntEnum):
    """Scheduling priority for one serialized runtime operation."""

    BACKGROUND = 10
    INTERACTIVE = 20


class AnkiProfileLoadMode(StrEnum):
    """Control whether a profile-bound operation may create physical state."""

    CREATE_OR_LOAD = "create_or_load"
    EXISTING_ONLY = "existing_only"


class AnkiOperationAccessMode(StrEnum):
    """Constrain the Anki actions available within one gateway session."""

    NORMAL = "normal"
    READ_ONLY = "read_only"
    MAINTENANCE = "maintenance"


class AnkiSyncMode(StrEnum):
    """Select the collection and media scope of one gateway-owned sync."""

    COLLECTION = "collection"
    COLLECTION_AND_MEDIA = "collection_and_media"
    MEDIA = "media"
    FULL_DOWNLOAD = "full_download"
    SERVER_DOWNLOAD_COLLECTION = "server_download_collection"
    SERVER_DOWNLOAD_MEDIA = "server_download_media"


class AnkiSyncErrorCode(StrEnum):
    """Stable sync failure codes returned across the gateway boundary."""

    FULL_SYNC_REQUIRED = "full_sync_required"
    COLLECTION_SYNC_FAILED = "collection_sync_failed"
    FULL_DOWNLOAD_FAILED = "full_download_failed"
    MEDIA_SYNC_FAILED = "media_sync_failed"
    CANCELLED = "cancelled"
    START_REJECTED = "start_rejected"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    ABORT_FAILED = "abort_failed"


@dataclass(frozen=True, slots=True)
class AnkiSyncResult:
    """Terminal successful result for one gateway-owned sync job."""

    job_id: str
    mode: AnkiSyncMode
    result: dict[str, Any]


def valid_server_download_collection_sync_output(value: object) -> bool:
    """Validate the closed no-upload proof for pinned collection download."""

    if not isinstance(value, Mapping) or set(value) != (
        SERVER_DOWNLOAD_COLLECTION_SYNC_OUTPUT_KEYS
    ):
        return False
    counts = {
        name: value.get(name)
        for name in (
            "collection_blocked_upload_request_count",
            "collection_download_request_count",
            "collection_upload_request_count",
        )
    }
    if any(
        not isinstance(count, int) or isinstance(count, bool) or count < 0
        for count in counts.values()
    ):
        return False
    transcript = value.get("collection_transport_transcript_sha256")
    if (
        not isinstance(transcript, str)
        or len(transcript) != 64
        or any(character not in "0123456789abcdef" for character in transcript)
    ):
        return False
    return (
        counts["collection_blocked_upload_request_count"] == 0
        and counts["collection_download_request_count"] == 1
        and counts["collection_upload_request_count"] == 0
        and value.get("download_only_transport") == SERVER_DOWNLOAD_COLLECTION_TRANSPORT
        and value.get("full_download_completed") is True
        and value.get("ordinary_sync") is False
        and value.get("upload") is False
    )


def valid_server_download_media_sync_output(
    value: object,
    *,
    reset_local_media: bool | None = None,
) -> bool:
    """Validate the closed no-upload proof emitted by the pinned media backend."""

    if not isinstance(value, Mapping) or set(value) != (
        SERVER_DOWNLOAD_MEDIA_SYNC_OUTPUT_KEYS
    ):
        return False
    observed_reset = value.get("local_media_reset")
    observed_empty = value.get("local_media_empty_before_sync")
    if (
        not isinstance(observed_reset, bool)
        or observed_empty is not observed_reset
        or (reset_local_media is not None and observed_reset is not reset_local_media)
    ):
        return False
    counts = {
        name: value.get(name)
        for name in (
            "local_pending_upload_count",
            "media_begin_request_count",
            "media_blocked_upload_request_count",
            "media_changes_request_count",
            "media_download_request_count",
            "media_sanity_request_count",
            "media_upload_request_count",
        )
    }
    if any(
        not isinstance(count, int) or isinstance(count, bool) or count < 0
        for count in counts.values()
    ):
        return False
    if (
        counts["local_pending_upload_count"] != 0
        or counts["media_begin_request_count"] != 1
        or counts["media_blocked_upload_request_count"] != 0
        or counts["media_sanity_request_count"] not in {0, 1}
        or counts["media_upload_request_count"] != 0
    ):
        return False
    transcript = value.get("media_transport_transcript_sha256")
    if (
        not isinstance(transcript, str)
        or len(transcript) != 64
        or any(character not in "0123456789abcdef" for character in transcript)
    ):
        return False
    progress = value.get("terminal_media_progress")
    if (
        not isinstance(progress, Mapping)
        or set(progress) != {"added", "checked", "removed"}
        or any(
            not isinstance(item, str) or len(item) > 512 for item in progress.values()
        )
    ):
        return False
    return (
        value.get("download_only_transport") == SERVER_DOWNLOAD_MEDIA_TRANSPORT
        and value.get("media_download_completed") is True
        and value.get("ordinary_sync") is False
        and value.get("upload") is False
    )


@dataclass(frozen=True, slots=True)
class AnkiRecoveryDestinationAuthorization:
    """Content-free durable authority to access one recovery destination."""

    schema_version: int
    app_user_id: int
    operation_id: str
    maintenance_owner: str
    account_id: str
    source_runtime_id: str
    destination_runtime_id: str
    profile_name: str
    target_id: str
    phase: str


@dataclass(frozen=True, slots=True)
class AnkiOperationContext:
    """Identity, ownership, and scheduling metadata for one Anki operation."""

    operation_id: str
    operation_name: str
    runtime_id: str
    profile_name: str | None
    account_id: str | None
    app_user_id: int | None
    actor_user_id: int | None
    profile_id: str | None
    priority: AnkiOperationPriority = AnkiOperationPriority.INTERACTIVE
    profile_load_mode: AnkiProfileLoadMode = AnkiProfileLoadMode.CREATE_OR_LOAD
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL
    profile_sync_state: dict[str, Any] | None = None
    maintenance_owner: str | None = None
    unload_on_close: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.access_mode, AnkiOperationAccessMode):
            raise TypeError("access_mode must be an AnkiOperationAccessMode")
        for value, label in (
            (self.operation_id, "operation_id"),
            (self.operation_name, "operation_name"),
            (self.runtime_id, "runtime_id"),
        ):
            if not value.strip():
                raise ValueError(f"{label} is required")
        if self.account_id is not None and not self.account_id.strip():
            raise ValueError("account_id cannot be blank")
        if self.profile_name is not None and not self.profile_name.strip():
            raise ValueError("profile_name cannot be blank")
        if self.access_mode is AnkiOperationAccessMode.MAINTENANCE:
            if self.maintenance_owner is None or not self.maintenance_owner.strip():
                raise ValueError("maintenance_owner is required for maintenance access")
        elif self.maintenance_owner is not None:
            raise ValueError("maintenance_owner requires maintenance access")


def validate_gateway_anki_action(
    action: str,
    params: Mapping[str, object] | None,
    *,
    access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL,
) -> str:
    """Normalize an action and enforce the gateway session capability."""

    cleaned_action = action.strip()
    if not cleaned_action:
        raise ValueError("AnkiConnect action is required")
    if not isinstance(access_mode, AnkiOperationAccessMode):
        raise TypeError("access mode must be an AnkiOperationAccessMode")

    pending: list[tuple[str, object]] = [(cleaned_action, params)]
    visited_multi_params: set[int] = set()
    while pending:
        candidate, candidate_params = pending.pop()
        if candidate in GATEWAY_RESERVED_SYNC_ACTIONS:
            raise ValueError(
                f"sync action {candidate!r} must use the gateway sync endpoint"
            )
        if candidate in GATEWAY_RESERVED_SHUTDOWN_ACTIONS:
            raise ValueError(
                f"shutdown action {candidate!r} is reserved for the local gateway"
            )
        if candidate != "multi":
            if (
                access_mode is AnkiOperationAccessMode.READ_ONLY
                and candidate not in GATEWAY_READ_ONLY_ACTIONS
            ):
                raise ValueError(
                    f"action {candidate!r} is not allowed in a read-only Anki session"
                )
            continue
        if not isinstance(candidate_params, Mapping):
            if access_mode is AnkiOperationAccessMode.READ_ONLY:
                raise ValueError(
                    "multi actions in a read-only Anki session require an actions list"
                )
            continue
        params_id = id(candidate_params)
        if params_id in visited_multi_params:
            continue
        visited_multi_params.add(params_id)
        actions = candidate_params.get("actions")
        if not isinstance(actions, list):
            if access_mode is AnkiOperationAccessMode.READ_ONLY:
                raise ValueError(
                    "multi actions in a read-only Anki session require an actions list"
                )
            continue
        for nested in actions:
            if not isinstance(nested, Mapping):
                if access_mode is AnkiOperationAccessMode.READ_ONLY:
                    raise ValueError(
                        "multi actions in a read-only Anki session must be objects"
                    )
                continue
            nested_action = nested.get("action")
            if not isinstance(nested_action, str):
                if access_mode is AnkiOperationAccessMode.READ_ONLY:
                    raise ValueError(
                        "multi actions in a read-only Anki session require action names"
                    )
                continue
            cleaned_nested_action = nested_action.strip()
            if not cleaned_nested_action:
                if access_mode is AnkiOperationAccessMode.READ_ONLY:
                    raise ValueError(
                        "multi actions in a read-only Anki session require action names"
                    )
                continue
            pending.append((cleaned_nested_action, nested.get("params")))
    return cleaned_action


def registration_runtime_id(instance_id: str) -> str:
    """Return the stable runtime identity for one registration instance."""

    cleaned = instance_id.strip()
    if not cleaned:
        raise ValueError("registration instance id is required")
    return f"registration:{cleaned}"
