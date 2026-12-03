"""Worker orchestration for queued user-level synchronization."""

from __future__ import annotations

import logging

from anki_builder_app.anki_runtime import (
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
    ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
    AnkiGatewayClientFactory,
    AnkiOperationContext,
    AnkiOperationPriority,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.errors import AnkiBusyError
from anki_builder_app.external.calls import external_call_failure_details
from anki_builder_app.deck_content.mutation_postconditions import (
    verify_mutation_postcondition,
)
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    UserIdentityRepository,
)

from .account_sync import AnkiAccountSyncService
from .failures import sync_failure
from .models import (
    MEDIA_SYNC_RESUME_DELAY_SECONDS,
    AnkiMutationIntentUnresolvedError,
    AnkiAccountSyncResult,
    AnkiUserSyncQueueJob,
    AnkiUserSyncWorkKind,
    AnkiUserSyncWaitReason,
    SYNC_QUEUE_WAIT_RETRY_SECONDS,
)
from .ports import AnkiUserSyncQueue
from .workflow import syncable_profiles_for_app_user

logger = logging.getLogger(__name__)


class AnkiUserSyncWorkerService:
    """Run queued user sync jobs through the shared Anki runtime gateway."""

    def __init__(
        self,
        *,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        queue: AnkiUserSyncQueue,
        account_sync: AnkiAccountSyncService,
        gateway: AnkiGatewayClientFactory,
    ) -> None:
        self.identities = identities
        self.accounts = accounts
        self.profiles = profiles
        self.queue = queue
        self.account_sync = account_sync
        self.gateway = gateway

    def run_once(self, *, max_jobs: int = 1) -> tuple[AnkiUserSyncQueueJob, ...]:
        """Process up to max_jobs entries synchronously."""

        processed: list[AnkiUserSyncQueueJob] = []
        processed_ids: set[str] = set()
        for _ in range(max(1, int(max_jobs))):
            job = self.queue.claim_next(
                exclude_job_ids=frozenset(processed_ids),
            )
            if job is None:
                break
            processed.append(self._process(job))
            processed_ids.add(job.id)
        return tuple(processed)

    def _process(self, job: AnkiUserSyncQueueJob) -> AnkiUserSyncQueueJob:
        if job.work_kind is AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise RuntimeError(
                "server-download recovery is operator-only and cannot be "
                "processed by the generic sync worker"
            )
        operation_name = _operation_name_for_work_kind(job.work_kind)

        app_user = self.identities.user_by_id(job.app_user_id)
        account = self.accounts.account_for_user(job.app_user_id)
        result: AnkiAccountSyncResult | None = None
        awaiting_admission = False
        wait_reason: AnkiUserSyncWaitReason | None = None
        try:
            if (
                app_user is None
                or account is None
                or account.registration_status not in {"registered", "syncing"}
            ):
                raise LookupError(
                    f"registered Anki account not found: {job.app_user_id}"
                )
            profiles = syncable_profiles_for_app_user(
                self.profiles,
                job.app_user_id,
            )
            if not profiles:
                raise LookupError(
                    f"no syncable study profiles found for app user: {job.app_user_id}"
                )
            postconditions = (
                self.queue.postconditions_for_sync_job(
                    job.id,
                    app_user_id=job.app_user_id,
                )
                if job.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
                else ()
            )
            self.queue.renew_lease(job)
            awaiting_admission = True
            with self.gateway.open_session(
                AnkiOperationContext(
                    operation_id=new_operation_id(),
                    operation_name=operation_name,
                    runtime_id=account.anki_runtime_id,
                    profile_name=account.anki_profile_name,
                    account_id=account.account_id,
                    app_user_id=job.app_user_id,
                    actor_user_id=None,
                    profile_id=None,
                    priority=AnkiOperationPriority.BACKGROUND,
                    profile_sync_state=account.required_sync_state(),
                )
            ) as client:
                awaiting_admission = False
                if self.queue.has_unresolved_mutation_intent(job.app_user_id):
                    raise AnkiMutationIntentUnresolvedError(
                        "an interrupted Anki mutation blocks synchronization"
                    )
                if (
                    job.work_kind is not AnkiUserSyncWorkKind.MUTATION_RECOVERY
                    and self.queue.has_unfinished_mutation_recovery(
                        job.app_user_id
                    )
                ):
                    wait_reason = AnkiUserSyncWaitReason.MUTATION_RECOVERY_PENDING
                elif job.work_kind is AnkiUserSyncWorkKind.MEDIA:
                    result = self.account_sync.continue_media(
                        client,
                        renew_lease=lambda: self.queue.renew_lease(job),
                    )
                else:
                    result = self.account_sync.synchronize(
                        client,
                        account,
                        profiles,
                        allow_full_download=(
                            job.work_kind is AnkiUserSyncWorkKind.ACCOUNT
                        ),
                        renew_lease=lambda: self.queue.renew_lease(job),
                    )
                    profiles_by_id = {
                        profile.profile_id: profile for profile in profiles
                    }
                    for postcondition in postconditions:
                        profile = profiles_by_id.get(postcondition.profile_id)
                        if profile is None:
                            raise LookupError(
                                "mutation postcondition study profile is unavailable"
                            )
                        self.queue.renew_lease(job)
                        verify_mutation_postcondition(
                            client,
                            profile,
                            postcondition,
                        )
        except Exception as exc:
            if awaiting_admission and isinstance(exc, AnkiBusyError):
                assert account is not None
                return self._defer_waiting(
                    job,
                    reason=AnkiUserSyncWaitReason.RUNTIME_BUSY,
                    runtime_id=account.anki_runtime_id,
                )
            logger.warning(
                "Anki user sync queue job failed: %s",
                exc,
                extra=external_call_failure_details(exc)
                | {"sync_job_id": job.id, "app_user_id": job.app_user_id},
            )
            return self.queue.complete_failure(
                job,
                sync_failure(exc),
                registration_payload_json=(
                    result.registration_payload_json
                    if result is not None
                    else None
                ),
            )
        if wait_reason is not None:
            return self._defer_waiting(
                job,
                reason=wait_reason,
                runtime_id=account.anki_runtime_id,
            )
        assert result is not None
        if result.media_pending:
            return self.queue.defer(
                job,
                delay_seconds=MEDIA_SYNC_RESUME_DELAY_SECONDS,
                registration_payload_json=result.registration_payload_json,
                work_kind=AnkiUserSyncWorkKind.MEDIA,
            )
        return self.queue.complete_success(
            job,
            registration_payload_json=result.registration_payload_json,
        )

    def _defer_waiting(
        self,
        job: AnkiUserSyncQueueJob,
        *,
        reason: AnkiUserSyncWaitReason,
        runtime_id: str,
    ) -> AnkiUserSyncQueueJob:
        deferred = self.queue.defer_waiting(job, reason=reason)
        logger.info(
            "Anki sync waiting job=%s runtime=%s reason=%s retry_seconds=%s",
            job.id,
            runtime_id,
            reason.value,
            SYNC_QUEUE_WAIT_RETRY_SECONDS,
            extra={
                "sync_job_id": job.id,
                "runtime_id": runtime_id,
                "sync_wait_reason": reason.value,
                "wait_delay_seconds": SYNC_QUEUE_WAIT_RETRY_SECONDS,
            },
        )
        return deferred


def _operation_name_for_work_kind(work_kind: AnkiUserSyncWorkKind) -> str:
    """Return the exact gateway authorization name for one typed work kind."""

    if work_kind is AnkiUserSyncWorkKind.ACCOUNT:
        return ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME
    if work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY:
        return ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME
    if work_kind is AnkiUserSyncWorkKind.MEDIA:
        return ANKI_USER_SYNC_MEDIA_OPERATION_NAME
    raise ValueError(f"unsupported Anki user sync work kind: {work_kind!r}")
