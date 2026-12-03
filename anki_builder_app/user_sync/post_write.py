"""Durable synchronization coordination around Anki mutations."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import cast

from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.models import AnkiOperationContext, AnkiSyncErrorCode
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationRecoveryRequiredError,
    MutationResult,
    MutationSyncRepository,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncBlockedError,
    PreWriteSyncError,
    PreWriteSyncOutcome,
    PreWriteSyncRetryableError,
    PreWriteSyncState,
    RemoteMutationStateConflictError,
    finish_post_write_sync,
    preflight_mutation_sync,
    require_pre_write_sync_ready,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
    MutationPostconditionMismatchError,
    verify_mutation_postcondition,
)
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.user_sync.mutation_outcome_repository import (
    PendingMutationPostconditionError,
    UnresolvedMutationFenceError,
)

from .failures import sync_failure
from .ports import MediaSyncRepository
from .models import (
    FOREGROUND_MEDIA_SYNC_SECONDS,
    MEDIA_SYNC_RESUME_DELAY_SECONDS,
    SYNC_ACTION_TIMEOUT_SECONDS,
    AnkiUserSyncQueueJob,
    AnkiUserSyncWorkKind,
    MutationRecoveryReconciliation,
    MutationRecoveryReconciliationState,
    PendingCancellation,
    PendingCancellationState,
)


POST_WRITE_RECOVERY_DELAY_SECONDS = SYNC_ACTION_TIMEOUT_SECONDS + 60
_TRACKING_ERROR_CODE = "sync_tracking_unavailable"
_UNRESOLVED_MUTATION_ERROR_CODE = "mutation_recovery_required"
_UNRESOLVED_MUTATION_ERROR_TEXT = (
    "an interrupted or blocked Anki mutation requires administrator inspection"
)
_ACTIVE_SYNC_ERROR_CODE = "sync_worker_active"
_ACTIVE_SYNC_ERROR_TEXT = (
    "another Anki synchronization is active; nothing was saved"
)
_PENDING_POSTCONDITION_ERROR_CODE = "mutation_postcondition_pending"
_PENDING_POSTCONDITION_ERROR_TEXT = (
    "a prior Anki change is awaiting card verification; nothing was saved"
)

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class DurablePostWriteSyncCoordinator:
    """Gate writes, then persist recovery before foreground post-write sync."""

    unit_of_work: CanonicalUnitOfWorkFactory
    app_user_id: int
    operation_name: str
    _operation: AnkiOperationContext | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _profile: StudyProfile | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _preflight_outcome: PreWriteSyncOutcome | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _preflight_error: PreWriteSyncError | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _preflight_repository_id: int | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _arm_error: PreWriteSyncError | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _armed_result: MutationResult | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _terminal_result: MutationResult | None = field(
        default=None,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if self.app_user_id <= 0:
            raise ValueError("mutation synchronization requires an application user")
        cleaned_operation_name = self.operation_name.strip()
        if not cleaned_operation_name:
            raise ValueError("mutation synchronization requires an operation name")
        self.operation_name = cleaned_operation_name

    @property
    def operation(self) -> AnkiOperationContext:
        """Return the repository-bound operation snapshot."""

        if self._operation is None:
            raise RuntimeError("mutation synchronization has not been bound")
        return self._operation

    @property
    def profile(self) -> StudyProfile | None:
        """Return the repository-bound study-target snapshot."""

        return self._profile

    def preflight(
        self,
        repository: MutationSyncRepository,
    ) -> PreWriteSyncOutcome:
        """Run the collection gate at most once for this mutation operation."""

        self._bind_repository(repository)
        repository_id = id(repository)
        if (
            self._preflight_repository_id is not None
            and self._preflight_repository_id != repository_id
        ):
            raise RuntimeError(
                "mutation sync preflight cannot be reused with another repository"
            )
        self._preflight_repository_id = repository_id
        if self._preflight_error is not None:
            raise self._preflight_error
        if self._preflight_outcome is not None:
            return self._preflight_outcome

        try:
            with self.unit_of_work.open() as work:
                # Check the pinned account/target before even a sync can touch
                # Anki. Repeat at arm time to cover changes during preflight.
                self._require_registered_account(work)
                unresolved = work.mutation_outcomes.has_unresolved_for_user(
                    self.app_user_id
                )
                unverified_postcondition = (
                    work.mutation_outcomes.has_unverified_postcondition_for_user(
                        self.app_user_id
                    )
                )
                active_sync = work.sync_queue.has_active_lease(self.app_user_id)
        except UnresolvedMutationFenceError as exc:
            outcome = PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code="account_binding_changed",
                error_type=type(exc).__name__,
                error_text=str(exc),
            )
            self._preflight_error = PreWriteSyncBlockedError(outcome)
            # Do not project this stale request onto the replacement account.
            raise self._preflight_error from exc
        except Exception as exc:
            tracking_outcome = _tracking_preflight_outcome(exc)
            tracking_error = PreWriteSyncRetryableError(tracking_outcome)
            self._record_failed_preflight_best_effort(tracking_outcome)
            self._preflight_error = tracking_error
            raise tracking_error from exc
        if unresolved:
            blocked_outcome = PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code=_UNRESOLVED_MUTATION_ERROR_CODE,
                error_type="MutationRecoveryRequired",
                error_text=_UNRESOLVED_MUTATION_ERROR_TEXT,
            )
            blocked_error = PreWriteSyncBlockedError(blocked_outcome)
            self._record_failed_preflight_best_effort(blocked_outcome)
            self._preflight_error = blocked_error
            raise blocked_error
        if active_sync:
            retryable_outcome = PreWriteSyncOutcome(
                PreWriteSyncState.RETRYABLE_FAILURE,
                error_code=_ACTIVE_SYNC_ERROR_CODE,
                error_type="AnkiUserSyncBusy",
                error_text=_ACTIVE_SYNC_ERROR_TEXT,
            )
            active_sync_error = PreWriteSyncRetryableError(retryable_outcome)
            self._record_failed_preflight_best_effort(retryable_outcome)
            self._preflight_error = active_sync_error
            raise active_sync_error
        if unverified_postcondition:
            retryable_outcome = PreWriteSyncOutcome(
                PreWriteSyncState.RETRYABLE_FAILURE,
                error_code=_PENDING_POSTCONDITION_ERROR_CODE,
                error_type="MutationPostconditionPending",
                error_text=_PENDING_POSTCONDITION_ERROR_TEXT,
            )
            verification_error = PreWriteSyncRetryableError(retryable_outcome)
            self._record_failed_preflight_best_effort(retryable_outcome)
            self._preflight_error = verification_error
            raise verification_error

        try:
            outcome = preflight_mutation_sync(repository)
        except PreWriteSyncError as exc:
            self._record_failed_preflight_best_effort(exc.outcome)
            self._preflight_error = exc
            raise

        if outcome.state is PreWriteSyncState.SYNCHRONIZED:
            try:
                self._record_account_sync(status="succeeded", error_text="")
            except Exception as exc:
                tracking_outcome = _tracking_preflight_outcome(exc)
                projection_error = PreWriteSyncRetryableError(tracking_outcome)
                self._record_failed_preflight_best_effort(tracking_outcome)
                self._preflight_error = projection_error
                raise projection_error from exc

        self._preflight_outcome = outcome
        return outcome

    def arm(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
    ) -> MutationResult:
        """Persist a global fence immediately before the first Anki write."""

        self._require_preflight_receipt(repository, mutation, action="arming")
        if mutation.commit_state is not MutationCommitState.ARMED:
            raise ValueError("mutation sync arming requires an armed intent")
        if self._arm_error is not None:
            raise self._arm_error
        if self._armed_result is not None:
            if mutation != self._armed_result:
                raise ValueError("mutation sync coordinator is armed for another intent")
            return self._armed_result
        try:
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                if work.sync_queue.has_active_lease(self.app_user_id):
                    raise PreWriteSyncRetryableError(
                        PreWriteSyncOutcome(
                            PreWriteSyncState.RETRYABLE_FAILURE,
                            error_code=_ACTIVE_SYNC_ERROR_CODE,
                            error_type="AnkiUserSyncBusy",
                            error_text=_ACTIVE_SYNC_ERROR_TEXT,
                        )
                    )
                work.mutation_outcomes.arm(
                    mutation,
                    app_user_id=self.app_user_id,
                    operation_name=self.operation_name,
                )
                if repository.sync_after_write:
                    work.sync_queue.project_collection_result(
                        self.app_user_id,
                        status="blocked",
                        error=_UNRESOLVED_MUTATION_ERROR_TEXT,
                    )
        except PreWriteSyncRetryableError as exc:
            self._record_failed_preflight_best_effort(exc.outcome)
            self._arm_error = exc
            raise
        except PendingMutationPostconditionError as exc:
            outcome = PreWriteSyncOutcome(
                PreWriteSyncState.RETRYABLE_FAILURE,
                error_code=_PENDING_POSTCONDITION_ERROR_CODE,
                error_type=type(exc).__name__,
                error_text=_PENDING_POSTCONDITION_ERROR_TEXT,
            )
            retryable_error = PreWriteSyncRetryableError(outcome)
            self._record_failed_preflight_best_effort(outcome)
            self._arm_error = retryable_error
            raise retryable_error from exc
        except UnresolvedMutationFenceError as exc:
            outcome = PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code=_UNRESOLVED_MUTATION_ERROR_CODE,
                error_type=type(exc).__name__,
                error_text=_UNRESOLVED_MUTATION_ERROR_TEXT,
            )
            blocked_error = PreWriteSyncBlockedError(outcome)
            self._record_failed_preflight_best_effort(outcome)
            self._arm_error = blocked_error
            raise blocked_error from exc
        except Exception as exc:
            outcome = _tracking_preflight_outcome(exc)
            tracking_error = PreWriteSyncRetryableError(outcome)
            self._record_failed_preflight_best_effort(outcome)
            self._arm_error = tracking_error
            raise tracking_error from exc
        self._armed_result = mutation
        return mutation

    def complete(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        postcondition: MutationPostcondition | None = None,
    ) -> MutationResult:
        """Complete collection sync without losing a known local mutation."""

        self._require_preflight_receipt(repository, mutation, action="completion")
        if self._terminal_result is not None:
            if mutation.identity != self._terminal_result.identity:
                raise ValueError("mutation sync coordinator completed another intent")
            if (
                self._terminal_result.sync.state
                is PostWriteSyncState.REMOTE_STATE_CONFLICT
            ):
                raise RemoteMutationStateConflictError(self._terminal_result)
            return self._terminal_result
        if mutation.commit_state is MutationCommitState.NO_CHANGES:
            if postcondition is not None:
                raise ValueError("a no-change mutation cannot have a postcondition")
            result = finish_post_write_sync(repository, mutation)
            if self._armed_result is not None:
                if mutation.identity != self._armed_result.identity:
                    raise ValueError("no-change result does not match the armed intent")
                try:
                    with self.unit_of_work.open() as work:
                        self._require_registered_account(work)
                        work.mutation_outcomes.finalize_armed(
                            result,
                            app_user_id=self.app_user_id,
                            operation_name=self.operation_name,
                        )
                        if repository.sync_after_write:
                            work.sync_queue.project_collection_result(
                                self.app_user_id,
                                status="succeeded",
                                error="",
                            )
                except Exception as exc:
                    blocked = _tracking_failure(result, exc)
                    self._terminal_result = blocked
                    raise MutationRecoveryRequiredError(
                        blocked,
                        message=(
                            "The attempted Anki changes were compensated, but "
                            "the durable mutation fence could not be cleared. "
                            "Do not retry; ask an administrator to inspect it."
                        ),
                    ) from exc
            else:
                self._record_best_effort(result)
            self._terminal_result = result
            return result
        self._require_armed_mutation(mutation)
        committed = replace(
            mutation,
            commit_state=MutationCommitState.COMMITTED,
        )
        if not repository.sync_after_write:
            result = finish_post_write_sync(repository, committed)
            try:
                with self.unit_of_work.open() as work:
                    self._require_registered_account(work)
                    work.mutation_outcomes.finalize_armed(
                        result,
                        app_user_id=self.app_user_id,
                        operation_name=self.operation_name,
                        postcondition=postcondition,
                    )
            except Exception as exc:
                logger.exception(
                    "Could not finalize a local-only armed mutation",
                    extra={"mutation_id": mutation.identity.operation_id},
                )
                result = _tracking_failure(committed, exc)
            self._terminal_result = result
            return result

        try:
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                recovery_job = work.sync_queue.enqueue(
                    app_user_id=self.app_user_id,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=POST_WRITE_RECOVERY_DELAY_SECONDS,
                )
                pending = replace(
                    committed,
                    sync=replace(committed.sync, sync_job_id=recovery_job.id),
                )
                work.mutation_outcomes.finalize_armed(
                    pending,
                    app_user_id=self.app_user_id,
                    operation_name=self.operation_name,
                    sync_job_id=recovery_job.id,
                    postcondition=postcondition,
                )
                work.sync_queue.project_collection_result(
                    self.app_user_id,
                    status="pending",
                    error="",
                )
        except Exception as exc:
            logger.exception(
                "Could not finalize the armed mutation before foreground sync",
                extra={"mutation_id": mutation.identity.operation_id},
            )
            self._terminal_result = _tracking_failure(committed, exc)
            return self._terminal_result

        result = finish_post_write_sync(repository, pending)
        if (
            result.sync.state is PostWriteSyncState.SYNCHRONIZED
            and postcondition is not None
        ):
            try:
                profile = self.profile
                if profile is None:
                    raise RuntimeError(
                        "mutation postcondition requires a study profile"
                    )
                verify_mutation_postcondition(repository, profile, postcondition)
            except MutationPostconditionMismatchError as exc:
                result = replace(
                    result,
                    sync=PostWriteSyncOutcome(
                        PostWriteSyncState.REMOTE_STATE_CONFLICT,
                        error_code=exc.code,
                        error_type=type(exc).__name__,
                        error_text=(
                            "the synchronized card state did not match the "
                            "persisted mutation receipt"
                        ),
                        sync_job_id=recovery_job.id,
                    ),
                )
            except Exception as exc:
                result = replace(
                    result,
                    sync=PostWriteSyncOutcome(
                        PostWriteSyncState.PENDING,
                        error_code="postcondition_verification_pending",
                        error_type=type(exc).__name__,
                        error_text=(
                            "post-sync card verification could not complete"
                        ),
                        sync_job_id=recovery_job.id,
                    ),
                )
        try:
            with self.unit_of_work.open() as work:
                record_foreground_result = True
                if result.sync.state is PostWriteSyncState.SYNCHRONIZED:
                    authoritative_job = work.sync_queue.schedule_pending(
                        recovery_job,
                        work_kind=AnkiUserSyncWorkKind.MEDIA,
                        delay_seconds=MEDIA_SYNC_RESUME_DELAY_SECONDS,
                        error="",
                    )
                    result = replace(
                        result,
                        sync=PostWriteSyncOutcome(
                            PostWriteSyncState.MEDIA_PENDING,
                            sync_job_id=authoritative_job.id,
                        ),
                    )
                elif result.sync.state is PostWriteSyncState.PENDING:
                    reconciliation = work.sync_queue.reconcile_foreground_pending(
                        recovery_job,
                        mutation_id=result.identity.operation_id,
                        operation_name=self.operation_name,
                        error_code=result.sync.error_code,
                        error_type=result.sync.error_type,
                        error_text=(
                            result.sync.error_text or result.sync.error_code
                        ),
                    )
                    result = _apply_pending_reconciliation(
                        result,
                        reconciliation,
                    )
                    record_foreground_result = False
                elif result.sync.state is PostWriteSyncState.BLOCKED:
                    cancellation = work.sync_queue.cancel_pending(
                        recovery_job,
                        error=result.sync.error_text or result.sync.error_code,
                    )
                    result = _apply_blocked_cancellation(result, cancellation)
                elif (
                    result.sync.state
                    is PostWriteSyncState.REMOTE_STATE_CONFLICT
                ):
                    cancellation = work.sync_queue.cancel_pending(
                        recovery_job,
                        error=result.sync.error_text,
                    )
                    active_recovery = _active_recovery_job(
                        cancellation,
                        app_user_id=self.app_user_id,
                    )
                    if active_recovery is not None:
                        result = replace(
                            result,
                            sync=PostWriteSyncOutcome(
                                PostWriteSyncState.PENDING,
                                error_code="postcondition_verification_pending",
                                error_type="RecoveryCancellationRace",
                                error_text=(
                                    "post-sync card conflict awaits durable recovery"
                                ),
                                sync_job_id=active_recovery.id,
                            ),
                        )
                if record_foreground_result:
                    work.mutation_outcomes.record(
                        result,
                        app_user_id=self.app_user_id,
                        operation_name=self.operation_name,
                        sync_job_id=result.sync.sync_job_id,
                        postcondition=postcondition,
                    )
                if (
                    result.sync.state
                    is PostWriteSyncState.REMOTE_STATE_CONFLICT
                ):
                    work.sync_queue.project_collection_result(
                        self.app_user_id,
                        status="failed",
                        error=result.sync.error_text or result.sync.error_code,
                    )
        except Exception as exc:
            logger.exception(
                "Could not finalize post-write sync recovery state",
                extra={"mutation_id": mutation.identity.operation_id},
            )
            self._terminal_result = _queued_tracking_failure(
                result,
                recovery_job.id,
                exc,
            )
            return self._terminal_result
        if result.sync.state is PostWriteSyncState.MEDIA_PENDING:
            result = self._continue_foreground_media(repository, result)
        self._terminal_result = result
        if result.sync.state is PostWriteSyncState.REMOTE_STATE_CONFLICT:
            raise RemoteMutationStateConflictError(result)
        return result

    def _continue_foreground_media(
        self, repository: MutationSyncRepository, result: MutationResult
    ) -> MutationResult:
        """Try one short upload only after claiming its durable recovery job."""

        try:
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                job = work.sync_queue.claim_foreground_media(
                    result.sync.sync_job_id, app_user_id=self.app_user_id
                )
            if job is None:
                return result
            failure = None
            resumable = False
            try:
                cast(MediaSyncRepository, repository).sync_media(
                    timeout_seconds=FOREGROUND_MEDIA_SYNC_SECONDS
                )
            except AnkiSyncError as exc:
                resumable = exc.code in {
                    AnkiSyncErrorCode.CANCELLED, AnkiSyncErrorCode.DEADLINE_EXCEEDED
                } and not exc.runtime_quarantined
                if not resumable:
                    failure = sync_failure(exc)
            except Exception as exc:
                failure = sync_failure(exc)
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                if resumable:
                    work.sync_queue.defer(
                        job, delay_seconds=MEDIA_SYNC_RESUME_DELAY_SECONDS,
                        registration_payload_json=None,
                    )
                elif failure is not None:
                    work.sync_queue.complete_failure(job, failure)
                else:
                    work.sync_queue.complete_success(job, registration_payload_json=None)
                    result = replace(result, sync=PostWriteSyncOutcome(
                        PostWriteSyncState.SYNCHRONIZED, sync_job_id=job.id
                    ))
            logger.info(
                "Foreground media sync finished state=%s",
                "pending" if resumable else "error" if failure else "synchronized",
            )
        except Exception:
            # The persisted lease and receipt survive a process/database failure.
            # Never report loss of the already committed card or release uncertain work.
            logger.exception("Could not finish foreground media sync tracking")
        return result

    def block(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        error_text: str,
    ) -> MutationResult:
        """Fence a possible partial write without synchronizing the collection."""

        self._require_preflight_receipt(repository, mutation, action="blocking")
        if self._terminal_result is not None:
            if mutation.identity != self._terminal_result.identity:
                raise ValueError("mutation sync coordinator completed another intent")
            return self._terminal_result
        self._require_armed_mutation(mutation)
        blocked = replace(
            mutation,
            commit_state=MutationCommitState.COMMITTED,
            sync=PostWriteSyncOutcome(
                PostWriteSyncState.BLOCKED,
                error_code=_UNRESOLVED_MUTATION_ERROR_CODE,
                error_type="MutationRecoveryRequired",
                error_text=error_text.strip()[:2000]
                or _UNRESOLVED_MUTATION_ERROR_TEXT,
            ),
        )
        try:
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                work.mutation_outcomes.finalize_armed(
                    blocked,
                    app_user_id=self.app_user_id,
                    operation_name=self.operation_name,
                )
                work.sync_queue.project_collection_result(
                    self.app_user_id,
                    status="blocked",
                    error=blocked.sync.error_text,
                )
        except Exception as exc:
            logger.exception(
                "Could not finalize a blocked partial mutation",
                extra={"mutation_id": mutation.identity.operation_id},
            )
            blocked = _tracking_failure(blocked, exc)
        self._terminal_result = blocked
        return blocked

    def _require_preflight_receipt(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        action: str,
    ) -> None:
        self._bind_repository(repository)
        if (
            self._preflight_repository_id is not None
            and self._preflight_repository_id != id(repository)
        ):
            raise RuntimeError(
                f"mutation sync {action} cannot use another repository"
            )
        require_pre_write_sync_ready(mutation.pre_sync)
        if self._preflight_error is not None:
            raise self._preflight_error
        if self._preflight_outcome is None:
            raise RuntimeError(
                f"mutation sync {action} requires a coordinator-issued preflight"
            )
        if mutation.pre_sync != self._preflight_outcome:
            raise ValueError(
                "mutation pre-write sync receipt does not match this coordinator"
            )

    def _bind_repository(self, repository: MutationSyncRepository) -> None:
        """Capture the exact request and target envelope before any sync."""

        operation = repository.operation_context
        profile = repository.profile
        if not isinstance(operation, AnkiOperationContext):
            raise TypeError("mutation repository requires an operation context")
        if profile is not None and not isinstance(profile, StudyProfile):
            raise TypeError("mutation repository requires a study profile")
        if (
            operation.app_user_id != self.app_user_id
            or operation.operation_name != self.operation_name
            or operation.account_id is None
            or operation.profile_name is None
            or profile is not None
            and (
                operation.profile_id != profile.profile_id
                or operation.runtime_id != profile.anki_runtime_id
                or profile.owner_user_id is None
                or profile.owner_user_id != operation.actor_user_id
            )
            or profile is None
            and operation.profile_id is not None
            or getattr(repository, "operation_id", operation.operation_id)
            != operation.operation_id
        ):
            raise ValueError(
                "mutation repository does not match its operation envelope"
            )
        if self._operation is None:
            self._operation = operation
            self._profile = profile
            return
        if operation != self._operation or profile != self._profile:
            raise RuntimeError(
                "mutation sync coordinator cannot be rebound to another envelope"
            )

    def _require_armed_mutation(self, mutation: MutationResult) -> None:
        if mutation.commit_state is not MutationCommitState.ARMED:
            raise ValueError("a committed mutation requires an armed intent receipt")
        if self._armed_result is None or mutation != self._armed_result:
            raise ValueError("mutation was not armed by this coordinator")

    def _require_registered_account(self, work: CanonicalUnitOfWork) -> None:
        account = work.accounts.account_for_user(self.app_user_id)
        operation = self.operation
        if (
            account is None
            or account.registration_status != "registered"
            or account.account_id != operation.account_id
            or account.anki_runtime_id != operation.runtime_id
            or account.anki_profile_name != operation.profile_name
        ):
            raise UnresolvedMutationFenceError(
                "Anki account binding changed before mutation"
            )
        if operation.profile_sync_state is not None:
            try:
                current_sync_state = account.required_sync_state()
            except ValueError as exc:
                raise UnresolvedMutationFenceError(
                    "Anki account credentials changed before mutation"
                ) from exc
            if current_sync_state != operation.profile_sync_state:
                raise UnresolvedMutationFenceError(
                    "Anki account credentials changed before mutation"
                )
        self._require_target_snapshot(work)

    def _require_target_snapshot(self, work: CanonicalUnitOfWork) -> None:
        expected = self.profile
        if expected is None:
            return
        target = work.targets.target_by_id(expected.profile_id)
        operation = self.operation
        if target is None or (
            target.app_user_id != self.app_user_id
            or target.anki_account_id != operation.account_id
            or not target.enabled
            or target.display_name != expected.display_name
            or target.source_language != expected.source_language
            or target.target_language != expected.target_language
            or target.language_pack_id != expected.language_pack_id
            or target.card_template_id != expected.card_template_id
            or target.deck_name != expected.deck_name
            or target.lookup_deck_name != expected.lookup_deck_name
            or target.model_name != expected.model_name
            or target.default_for_language != expected.is_default
            or target.guild_id != expected.guild_id
            or target.channel_id != expected.channel_id
        ):
            raise UnresolvedMutationFenceError(
                "study target changed before mutation"
            )

    def _record_failed_preflight_best_effort(
        self,
        outcome: PreWriteSyncOutcome,
    ) -> None:
        status = (
            "blocked"
            if outcome.state is PreWriteSyncState.BLOCKED
            else "failed"
        )
        try:
            self._record_account_sync(
                status=status,
                error_text=outcome.error_text or outcome.error_code,
            )
        except UnresolvedMutationFenceError:
            logger.info("Skipped stale preflight status for a changed Anki binding")
        except Exception:
            logger.exception(
                "Could not persist failed pre-write sync state",
                extra={
                    "app_user_id": self.app_user_id,
                    "pre_write_sync_state": outcome.state.value,
                },
            )

    def _record_account_sync(self, *, status: str, error_text: str) -> None:
        with self.unit_of_work.open() as work:
            self._require_registered_account(work)
            work.sync_queue.project_collection_result(
                self.app_user_id,
                status=status,
                error=error_text,
            )

    def _record_best_effort(self, result: MutationResult) -> None:
        try:
            with self.unit_of_work.open() as work:
                work.mutation_outcomes.record(
                    result,
                    app_user_id=self.app_user_id,
                    operation_name=self.operation_name,
                )
        except Exception:
            logger.exception(
                "Could not persist completed mutation outcome",
                extra={"mutation_id": result.identity.operation_id},
            )


# The expanded name is available to callers that describe the full boundary;
# the attested provider retains the historical class name above.
DurableMutationSyncCoordinator = DurablePostWriteSyncCoordinator


def _apply_blocked_cancellation(
    result: MutationResult,
    cancellation: PendingCancellation,
) -> MutationResult:
    """Resolve a foreground blocker against the queue's authoritative state."""

    authoritative = cancellation.authoritative_job
    sync_job_id = authoritative.id if authoritative is not None else ""
    if cancellation.state is PendingCancellationState.SUCCEEDED:
        return replace(
            result,
            sync=PostWriteSyncOutcome(
                PostWriteSyncState.SYNCHRONIZED,
                sync_job_id=sync_job_id,
            ),
        )
    active_recovery = (
        cancellation.state is PendingCancellationState.RUNNING
        or cancellation.state in {
            PendingCancellationState.SUPERSEDED,
            PendingCancellationState.MISSING,
        }
        and authoritative is not None
        and authoritative.status in {"pending", "running"}
    )
    if active_recovery:
        return replace(
            result,
            sync=replace(
                result.sync,
                state=PostWriteSyncState.PENDING,
                sync_job_id=sync_job_id,
            ),
        )

    error_text = cancellation.terminal_error or result.sync.error_text
    return replace(
        result,
        sync=replace(
            result.sync,
            error_text=error_text,
            sync_job_id=sync_job_id,
        ),
    )


def _apply_pending_reconciliation(
    result: MutationResult,
    reconciliation: MutationRecoveryReconciliation,
) -> MutationResult:
    """Use the durable worker result that won a foreground pending race."""

    state = {
        MutationRecoveryReconciliationState.PENDING: PostWriteSyncState.PENDING,
        MutationRecoveryReconciliationState.SYNCHRONIZED: (
            PostWriteSyncState.SYNCHRONIZED
        ),
        MutationRecoveryReconciliationState.MEDIA_PENDING: (
            PostWriteSyncState.MEDIA_PENDING
        ),
        MutationRecoveryReconciliationState.BLOCKED: PostWriteSyncState.BLOCKED,
        MutationRecoveryReconciliationState.REMOTE_STATE_CONFLICT: (
            PostWriteSyncState.REMOTE_STATE_CONFLICT
        ),
        MutationRecoveryReconciliationState.DISCARDED_BY_SERVER_RECOVERY: (
            PostWriteSyncState.DISCARDED_BY_SERVER_RECOVERY
        ),
    }[reconciliation.state]
    return replace(
        result,
        sync=PostWriteSyncOutcome(
            state,
            error_code=reconciliation.error_code,
            error_type=reconciliation.error_type,
            error_text=reconciliation.error_text,
            sync_job_id=reconciliation.sync_job_id,
        ),
    )


def _active_recovery_job(
    cancellation: PendingCancellation,
    *,
    app_user_id: int,
) -> AnkiUserSyncQueueJob | None:
    """Return recovery work that can still prove a raced postcondition."""

    authoritative = cancellation.authoritative_job
    if (
        authoritative is not None
        and authoritative.app_user_id == app_user_id
        and authoritative.work_kind is AnkiUserSyncWorkKind.MUTATION_RECOVERY
        and authoritative.status in {"pending", "running"}
    ):
        return authoritative
    return None


def _tracking_failure(result: MutationResult, exc: Exception) -> MutationResult:
    return replace(
        result,
        sync=PostWriteSyncOutcome(
            PostWriteSyncState.BLOCKED,
            error_code=_TRACKING_ERROR_CODE,
            error_type=type(exc).__name__,
            error_text=(
                "Post-write synchronization recovery could not be recorded: "
                f"{exc}"
            ),
        ),
    )


def _tracking_preflight_outcome(exc: Exception) -> PreWriteSyncOutcome:
    return PreWriteSyncOutcome(
        PreWriteSyncState.RETRYABLE_FAILURE,
        error_code=_TRACKING_ERROR_CODE,
        error_type=type(exc).__name__,
        error_text=(
            "collection readiness could not be verified in canonical storage"
        ),
    )


def _queued_tracking_failure(
    result: MutationResult,
    recovery_job_id: str,
    exc: Exception,
) -> MutationResult:
    state = (
        PostWriteSyncState.MEDIA_PENDING
        if result.sync.state
        in {
            PostWriteSyncState.SYNCHRONIZED,
            PostWriteSyncState.MEDIA_PENDING,
        }
        else PostWriteSyncState.PENDING
    )
    return replace(
        result,
        sync=PostWriteSyncOutcome(
            state,
            error_code=_TRACKING_ERROR_CODE,
            error_type=type(exc).__name__,
            error_text=(
                "Post-write synchronization recovery remains queued, but its "
                f"latest state could not be recorded: {exc}"
            ),
            sync_job_id=recovery_job_id,
        ),
    )
