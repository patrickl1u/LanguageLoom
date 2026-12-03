"""Mutation-boundary test doubles."""

from __future__ import annotations

from dataclasses import replace

from anki_builder_app.deck_content.mutation_results import (
    MutationCommitState,
    MutationResult,
    MutationSyncRepository,
    PostWriteSyncOutcome,
    PostWriteSyncState,
    PreWriteSyncError,
    PreWriteSyncOutcome,
    finish_post_write_sync,
    preflight_mutation_sync,
    require_pre_write_sync_ready,
)
from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
)


class ImmediateMutationSyncCoordinator:
    """Run mutation sync inline without durable queue infrastructure."""

    def __init__(self) -> None:
        self._preflight_outcome: PreWriteSyncOutcome | None = None
        self._preflight_error: PreWriteSyncError | None = None
        self._repository_id: int | None = None
        self._armed_mutation: MutationResult | None = None
        self.arm_calls = 0
        self.block_calls = 0
        self.complete_calls = 0
        self.completed_postcondition: MutationPostcondition | None = None

    def preflight(
        self,
        repository: MutationSyncRepository,
    ) -> PreWriteSyncOutcome:
        repository_id = id(repository)
        if self._repository_id is not None and self._repository_id != repository_id:
            raise RuntimeError(
                "mutation sync coordinator cannot be reused with another repository"
            )
        self._repository_id = repository_id
        if self._preflight_error is not None:
            raise self._preflight_error
        if self._preflight_outcome is None:
            try:
                self._preflight_outcome = preflight_mutation_sync(repository)
            except PreWriteSyncError as exc:
                self._preflight_error = exc
                raise
        return self._preflight_outcome

    def arm(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
    ) -> MutationResult:
        """Arm one in-memory mutation intent before its first test write."""

        self.arm_calls += 1
        if self._repository_id is not None and self._repository_id != id(repository):
            raise RuntimeError(
                "mutation sync coordinator cannot be reused with another repository"
            )
        require_pre_write_sync_ready(mutation.pre_sync)
        if self._preflight_outcome is None:
            raise RuntimeError(
                "mutation sync arm requires a coordinator-issued preflight"
            )
        if mutation.pre_sync != self._preflight_outcome:
            raise ValueError(
                "mutation pre-write sync receipt does not match this coordinator"
            )
        if mutation.commit_state is not MutationCommitState.ARMED:
            raise ValueError("mutation sync arm requires an armed intent")
        if self._armed_mutation is not None:
            if self._armed_mutation.identity != mutation.identity:
                raise ValueError("mutation sync coordinator is already armed")
            return self._armed_mutation
        self._armed_mutation = mutation
        return mutation

    def complete(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        postcondition: MutationPostcondition | None = None,
    ) -> MutationResult:
        self.completed_postcondition = postcondition
        self.complete_calls += 1
        if self._repository_id is not None and self._repository_id != id(repository):
            raise RuntimeError(
                "mutation sync coordinator cannot be reused with another repository"
            )
        require_pre_write_sync_ready(mutation.pre_sync)
        if self._preflight_outcome is None:
            raise RuntimeError(
                "mutation sync completion requires a coordinator-issued preflight"
            )
        if mutation.pre_sync != self._preflight_outcome:
            raise ValueError(
                "mutation pre-write sync receipt does not match this coordinator"
            )
        if mutation.commit_state is MutationCommitState.ARMED:
            if self._armed_mutation is None:
                raise RuntimeError("armed mutation was not registered before completion")
            if self._armed_mutation.identity != mutation.identity:
                raise ValueError("completed mutation does not match the armed intent")
            mutation = replace(
                mutation,
                commit_state=MutationCommitState.COMMITTED,
            )
            self._armed_mutation = None
        return finish_post_write_sync(repository, mutation)

    def block(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        error_text: str,
    ) -> MutationResult:
        """Record a partial test mutation as blocked without syncing it."""

        self.block_calls += 1
        if self._repository_id is not None and self._repository_id != id(repository):
            raise RuntimeError(
                "mutation sync coordinator cannot be reused with another repository"
            )
        if self._armed_mutation is None:
            raise RuntimeError("mutation must be armed before it can be blocked")
        if self._armed_mutation.identity != mutation.identity:
            raise ValueError("blocked mutation does not match the armed intent")
        return replace(
            mutation,
            commit_state=MutationCommitState.COMMITTED,
            sync=PostWriteSyncOutcome(
                PostWriteSyncState.BLOCKED,
                error_text=error_text,
                sync_job_id=mutation.sync.sync_job_id,
            ),
        )
