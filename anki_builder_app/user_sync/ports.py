"""Application-facing persistence contract for the user sync queue."""

from __future__ import annotations

from typing import Protocol

from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
)
from .models import (
    AnkiUserSyncQueueJob,
    AnkiUserSyncFailure,
    AnkiUserSyncWorkKind,
    AnkiUserSyncWaitReason,
    MutationRecoveryReconciliation,
    PendingCancellation,
)


class MediaSyncRepository(Protocol):
    """Media continuation on an already owned, profile-bound gateway session."""

    def sync_media(self, *, timeout_seconds: float) -> None: ...


class AnkiUserSyncQueue(Protocol):
    """Queue operations consumed outside the SQLite adapter."""

    def enqueue(
        self,
        *,
        app_user_id: int,
        profile_count: int = 0,
        max_attempts: int = 3,
        work_kind: AnkiUserSyncWorkKind = AnkiUserSyncWorkKind.ACCOUNT,
        delay_seconds: int = 0,
        require_registered: bool = False,
    ) -> AnkiUserSyncQueueJob: ...

    def authorize_server_download_recovery(
        self,
        *,
        app_user_id: int,
        operation_id: str,
        maintenance_owner: str,
        max_attempts: int = 3,
    ) -> AnkiUserSyncQueueJob: ...

    def claim_next(
        self,
        *,
        exclude_job_ids: frozenset[str] = frozenset(),
    ) -> AnkiUserSyncQueueJob | None: ...

    def claim_foreground_media(
        self, sync_job_id: str, *, app_user_id: int
    ) -> AnkiUserSyncQueueJob | None: ...

    def claim_server_download_recovery(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> AnkiUserSyncQueueJob | None: ...

    def complete_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        registration_payload_json: str | None = None,
    ) -> AnkiUserSyncQueueJob: ...

    def supersede_pending_for_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        lease_token: str,
    ) -> tuple[str, ...]: ...

    def fail_server_download_recovery(
        self,
        job: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
    ) -> AnkiUserSyncQueueJob: ...

    def renew_lease(
        self,
        job: AnkiUserSyncQueueJob,
    ) -> AnkiUserSyncQueueJob: ...

    def complete_success(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        registration_payload_json: str | None,
    ) -> AnkiUserSyncQueueJob: ...

    def complete_failure(
        self,
        job: AnkiUserSyncQueueJob,
        failure: AnkiUserSyncFailure,
        *,
        registration_payload_json: str | None = None,
    ) -> AnkiUserSyncQueueJob: ...

    def defer(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        delay_seconds: int,
        registration_payload_json: str | None,
        work_kind: AnkiUserSyncWorkKind | None = None,
    ) -> AnkiUserSyncQueueJob: ...

    def defer_waiting(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        reason: AnkiUserSyncWaitReason,
    ) -> AnkiUserSyncQueueJob: ...

    def schedule_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        work_kind: AnkiUserSyncWorkKind,
        delay_seconds: int,
        error: str = "",
    ) -> AnkiUserSyncQueueJob: ...

    def reconcile_foreground_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        mutation_id: str,
        operation_name: str,
        error_code: str,
        error_type: str,
        error_text: str,
    ) -> MutationRecoveryReconciliation: ...

    def cancel_pending(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        error: str,
    ) -> PendingCancellation: ...

    def list_jobs(self, *, limit: int = 50) -> list[AnkiUserSyncQueueJob]: ...

    def has_media_job_for_reconciliation(self, app_user_id: int) -> bool: ...

    def has_active_lease(self, app_user_id: int) -> bool: ...

    def has_unfinished_mutation_recovery(self, app_user_id: int) -> bool: ...

    def has_unfinished_sync(self, app_user_id: int) -> bool: ...

    def has_unresolved_mutation_intent(self, app_user_id: int) -> bool: ...

    def postconditions_for_sync_job(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> tuple[MutationPostcondition, ...]: ...

    def project_collection_result(
        self,
        app_user_id: int,
        *,
        status: str,
        error: str = "",
    ) -> None: ...

    def delete_for_user(self, app_user_id: int) -> None: ...
