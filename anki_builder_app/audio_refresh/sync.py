"""Hand completed audio writes to the existing durable synchronization worker."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from anki_builder_app.deck_content.mutation_postconditions import MutationPostcondition
from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationRecoveryRequiredError,
    MutationResult,
    MutationSyncRepository,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncBlockedError,
    PreWriteSyncOutcome,
    PreWriteSyncState,
)
from anki_builder_app.user_sync.models import AnkiUserSyncWorkKind
from anki_builder_app.user_sync.post_write import DurablePostWriteSyncCoordinator


@dataclass(slots=True)
class AudioRefreshPostWriteSyncCoordinator(DurablePostWriteSyncCoordinator):
    """Reuse canonical mutation authority with an explicit background completion."""

    _background_postcondition: MutationPostcondition | None = field(default=None, init=False, repr=False)

    def preflight(self, repository: MutationSyncRepository) -> PreWriteSyncOutcome:
        self._bind_repository(repository)
        if not repository.sync_after_write:
            raise PreWriteSyncBlockedError(PreWriteSyncOutcome(
                PreWriteSyncState.BLOCKED,
                error_code="background_sync_required",
                error_type="AudioRefreshSyncDisabled",
                error_text="Audio refresh requires durable collection and media synchronization.",
            ))
        return super(AudioRefreshPostWriteSyncCoordinator, self).preflight(repository)

    def complete_background(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        postcondition: MutationPostcondition,
    ) -> MutationResult:
        """Atomically finalize intent and queue verification, without Anki I/O."""

        self._require_preflight_receipt(repository, mutation, action="background completion")
        self._require_armed_mutation(mutation)
        if not repository.sync_after_write:
            raise ValueError("background audio completion requires synchronization")
        profile = self.profile
        if (
            not isinstance(postcondition, MutationPostcondition)
            or profile is None
            or postcondition.profile_id != profile.profile_id
            or postcondition.card_template_id != profile.card_template_id
            or postcondition.model_name != profile.model_name
        ):
            raise ValueError("background audio completion requires the captured profile postcondition")
        if self._terminal_result is not None:
            if mutation.identity != self._terminal_result.identity or postcondition != self._background_postcondition:
                raise ValueError("background audio completion is already bound to another result")
            if self._terminal_result.sync.state is PostWriteSyncState.BLOCKED:
                raise MutationRecoveryRequiredError(self._terminal_result)
            return self._terminal_result

        self._background_postcondition = postcondition
        committed = replace(
            mutation,
            commit_state=MutationCommitState.COMMITTED,
            sync=PostWriteSyncOutcome(PostWriteSyncState.PENDING),
        )
        try:
            with self.unit_of_work.open() as work:
                self._require_registered_account(work)
                recovery = work.sync_queue.enqueue(
                    app_user_id=self.app_user_id,
                    work_kind=AnkiUserSyncWorkKind.MUTATION_RECOVERY,
                    delay_seconds=0,
                )
                pending = replace(committed, sync=PostWriteSyncOutcome(
                    PostWriteSyncState.PENDING, sync_job_id=recovery.id,
                ))
                work.mutation_outcomes.finalize_armed(
                    pending,
                    app_user_id=self.app_user_id,
                    operation_name=self.operation_name,
                    sync_job_id=recovery.id,
                    postcondition=postcondition,
                )
                work.sync_queue.project_collection_result(self.app_user_id, status="pending", error="")
        except Exception as error:
            blocked = replace(committed, sync=PostWriteSyncOutcome(
                PostWriteSyncState.BLOCKED,
                error_code="sync_tracking_unavailable",
                error_type=type(error).__name__,
                error_text="The completed audio write requires durable recovery before another mutation.",
            ))
            self._terminal_result = blocked
            raise MutationRecoveryRequiredError(blocked) from error
        self._terminal_result = pending
        return pending
