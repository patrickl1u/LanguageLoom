"""Mutation readiness, commit, and post-write synchronization outcomes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, TypeVar

from anki_builder_app.deck_content.mutation_postconditions import (
    MutationPostcondition,
)
from anki_builder_app.external.calls import external_call_failure_details


logger = logging.getLogger(__name__)
_ResultT = TypeVar("_ResultT")


class MutationCommitState(str, Enum):
    """Whether an application mutation reached its persistence boundary."""

    ARMED = "armed"
    COMMITTED = "committed"
    NO_CHANGES = "no_changes"


class PreWriteSyncState(str, Enum):
    """State of the collection-sync gate before a local mutation."""

    NOT_REQUESTED = "not_requested"
    SYNCHRONIZED = "synchronized"
    RETRYABLE_FAILURE = "retryable_failure"
    BLOCKED = "blocked"


class PostWriteSyncState(str, Enum):
    """State of synchronization after a locally completed mutation."""

    NOT_REQUESTED = "not_requested"
    SYNCHRONIZED = "synchronized"
    MEDIA_PENDING = "media_pending"
    PENDING = "pending"
    BLOCKED = "blocked"
    REMOTE_STATE_CONFLICT = "remote_state_conflict"
    DISCARDED_BY_SERVER_RECOVERY = "discarded_by_server_recovery"


@dataclass(frozen=True, slots=True)
class MutationIdentity:
    """Stable identity for one user-requested mutation."""

    operation_id: str

    def __post_init__(self) -> None:
        cleaned = self.operation_id.strip()
        if not cleaned:
            raise ValueError("mutation operation id is required")
        object.__setattr__(self, "operation_id", cleaned)


@dataclass(frozen=True, slots=True)
class PreWriteSyncOutcome:
    """Receipt proving whether it was safe to begin a local mutation."""

    state: PreWriteSyncState
    error_code: str = ""
    error_type: str = ""
    error_text: str = ""

    @property
    def allows_mutation(self) -> bool:
        return self.state in {
            PreWriteSyncState.NOT_REQUESTED,
            PreWriteSyncState.SYNCHRONIZED,
        }

    @property
    def requires_attention(self) -> bool:
        return not self.allows_mutation


@dataclass(frozen=True, slots=True)
class PostWriteSyncOutcome:
    """Independent result of synchronization after a local mutation."""

    state: PostWriteSyncState
    error_code: str = ""
    error_type: str = ""
    error_text: str = ""
    sync_job_id: str = ""

    @property
    def requires_attention(self) -> bool:
        return self.state in {
            PostWriteSyncState.PENDING,
            PostWriteSyncState.BLOCKED,
            PostWriteSyncState.REMOTE_STATE_CONFLICT,
        }


@dataclass(frozen=True, slots=True)
class MutationResult:
    """Known local outcome plus its separately tracked synchronization state."""

    identity: MutationIdentity
    commit_state: MutationCommitState
    pre_sync: PreWriteSyncOutcome
    sync: PostWriteSyncOutcome


@dataclass(frozen=True, slots=True)
class EditMutationResult:
    """Fields persisted by an edit and the resulting mutation state."""

    fields: dict[str, str]
    mutation: MutationResult


class MutationSyncRepository(Protocol):
    """Minimum repository behavior needed around a mutation boundary."""

    @property
    def operation_context(self) -> object: ...

    @property
    def profile(self) -> object: ...

    @property
    def sync_after_write(self) -> bool: ...

    def sync_full(self) -> None: ...

    def notes_info(self, note_ids: list[int]) -> list[dict]: ...

    def cards_info(self, card_ids: list[int]) -> list[dict]: ...

    def are_cards_suspended(self, card_ids: list[int]) -> dict[int, bool]: ...


class MutationSyncCoordinator(Protocol):
    """Injected boundary for preflight, completion, and durable follow-up."""

    def preflight(
        self,
        repository: MutationSyncRepository,
    ) -> PreWriteSyncOutcome: ...

    def arm(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
    ) -> MutationResult: ...

    def complete(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        postcondition: MutationPostcondition | None = None,
    ) -> MutationResult: ...

    def block(
        self,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        error_text: str,
    ) -> MutationResult: ...


# This name is retained because the attested workflow provider imports it.  The
# boundary now covers the pre-write gate and intent fence as well as post-write
# recovery; both names intentionally resolve to the same protocol.
PostWriteSyncCoordinator = MutationSyncCoordinator


class PreWriteSyncError(RuntimeError):
    """Safe application failure raised before any local mutation begins."""

    retryable: bool

    def __init__(self, message: str, outcome: PreWriteSyncOutcome) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.error_code = outcome.error_code


class PreWriteSyncRetryableError(PreWriteSyncError):
    """A temporary collection-sync failure that is safe to retry."""

    retryable = True

    def __init__(self, outcome: PreWriteSyncOutcome) -> None:
        super().__init__(
            "Anki collection sync could not finish before saving. "
            "Nothing was saved; please retry.",
            outcome,
        )


class PreWriteSyncBlockedError(PreWriteSyncError):
    """A collection-sync blocker requiring operator attention."""

    retryable = False

    def __init__(self, outcome: PreWriteSyncOutcome) -> None:
        super().__init__(
            (
                "AnkiWeb requires collection recovery before saving. Nothing was saved. "
                "No full upload or replacement was performed. If you changed Anki "
                "accounts, reconnect through /setup; otherwise ask an administrator "
                "to preserve unsynced changes and check download-only recovery. "
                "You can retry this card after the connection is repaired."
                if outcome.error_code == "full_sync_required"
                else "Your Anki connection or study profile changed, or setup is "
                "not ready. Nothing was saved. Check /setup and /profile, then "
                "start a new Add request."
                if outcome.error_code == "account_binding_changed"
                else "Anki collection sync must be resolved before saving. "
                "Nothing was saved; administrator attention is required."
            ),
            outcome,
        )


class MutationRecoveryRequiredError(RuntimeError):
    """Safe failure raised after an Anki write may already have committed."""

    retryable = False

    def __init__(
        self,
        mutation: MutationResult | None,
        *,
        message: str | None = None,
    ) -> None:
        super().__init__(
            message
            or (
                "Anki changes were saved or may have committed before the "
                "operation failed. Synchronization recovery is pending or "
                "required. Do not retry this operation; ask an administrator "
                "to inspect the recorded mutation."
            )
        )
        self.mutation = mutation


class EditMutationRecoveryRequiredError(MutationRecoveryRequiredError):
    """Post-write edit failure with the durable mutation result for rendering."""

    def __init__(
        self,
        result: EditMutationResult,
        *,
        message: str | None = None,
    ) -> None:
        super().__init__(result.mutation, message=message)
        self.result = result


class RemoteMutationStateConflictError(MutationRecoveryRequiredError):
    """A synchronized collection no longer contains the written card state."""

    def __init__(self, mutation: MutationResult) -> None:
        super().__init__(
            mutation,
            message=(
                "Anki synchronization finished, but the saved card state did not "
                "survive on the authoritative collection. Nothing will be retried "
                "automatically; review the refreshed preview before saving again."
            ),
        )


class MutationWriteGuard:
    """Complete one durable mutation when a guarded write path later fails."""

    def __init__(
        self,
        coordinator: MutationSyncCoordinator,
        repository: MutationSyncRepository,
        mutation: MutationResult,
        *,
        error_factory: Callable[
            [MutationResult], MutationRecoveryRequiredError
        ] = MutationRecoveryRequiredError,
    ) -> None:
        if mutation.commit_state is not MutationCommitState.ARMED:
            raise ValueError("mutation write guard requires an armed intent receipt")
        self._coordinator = coordinator
        self._repository = repository
        self._mutation = mutation
        self._error_factory = error_factory
        self._write_started = False
        self._armed = False
        self._completed: MutationResult | None = None

    @property
    def write_started(self) -> bool:
        """Whether a guarded Anki call may already have changed state."""

        return self._write_started

    def run(
        self,
        operation: Callable[[], _ResultT],
        *,
        may_write: bool = False,
    ) -> _ResultT:
        """Run a step and convert failures after the first write into recovery."""

        if may_write:
            self.mark_write_started()
        try:
            return operation()
        except MutationRecoveryRequiredError:
            raise
        except Exception as exc:
            if not self._write_started:
                raise
            raise self.recovery_error(exc) from exc

    def mark_write_started(self) -> None:
        """Mark a compound path immediately before an unwrapped Anki write."""

        if not self._armed:
            self._mutation = self._coordinator.arm(
                self._repository,
                self._mutation,
            )
            self._armed = True
        self._write_started = True

    @property
    def mutation(self) -> MutationResult:
        """Return the authoritative armed receipt for eventual completion."""

        return self._mutation

    def recovery_error(
        self,
        cause: Exception | None = None,
    ) -> MutationRecoveryRequiredError:
        """Block the guarded mutation once and return its safe typed error."""

        if not self._write_started:
            raise RuntimeError("mutation recovery requires an attempted Anki write")
        if self._completed is None:
            error_text = "Anki write may have partially committed; recovery required"
            if cause is not None:
                error_text = f"{error_text} ({type(cause).__name__})"
            self._completed = self._coordinator.block(
                self._repository,
                self._mutation,
                error_text=error_text,
            )
        return self._error_factory(self._completed)


def pending_mutation(
    identity: MutationIdentity,
    *,
    pre_sync: PreWriteSyncOutcome,
) -> MutationResult:
    """Return the known-committed state before post-write sync is attempted."""

    require_pre_write_sync_ready(pre_sync)
    return MutationResult(
        identity=identity,
        commit_state=MutationCommitState.COMMITTED,
        pre_sync=pre_sync,
        sync=PostWriteSyncOutcome(PostWriteSyncState.PENDING),
    )


def armed_mutation(
    identity: MutationIdentity,
    *,
    pre_sync: PreWriteSyncOutcome,
) -> MutationResult:
    """Return an intent receipt that must be durably armed before any write."""

    require_pre_write_sync_ready(pre_sync)
    return MutationResult(
        identity=identity,
        commit_state=MutationCommitState.ARMED,
        pre_sync=pre_sync,
        sync=PostWriteSyncOutcome(PostWriteSyncState.PENDING),
    )


def no_change_mutation(
    identity: MutationIdentity,
    *,
    pre_sync: PreWriteSyncOutcome | None = None,
) -> MutationResult:
    """Return a result for a request that made no local changes."""

    return MutationResult(
        identity=identity,
        commit_state=MutationCommitState.NO_CHANGES,
        pre_sync=(
            pre_sync
            if pre_sync is not None
            else PreWriteSyncOutcome(PreWriteSyncState.NOT_REQUESTED)
        ),
        sync=PostWriteSyncOutcome(PostWriteSyncState.NOT_REQUESTED),
    )


def preflight_mutation_sync(
    repository: MutationSyncRepository,
) -> PreWriteSyncOutcome:
    """Synchronize before a write or raise a safe failure before mutation."""

    if not repository.sync_after_write:
        return PreWriteSyncOutcome(PreWriteSyncState.NOT_REQUESTED)
    try:
        repository.sync_full()
    except Exception as exc:
        typed_sync = _typed_sync_failure(exc)
        blocked = typed_sync is not None and (
            typed_sync[0] == "full_sync_required" or not typed_sync[1]
        )
        state = (
            PreWriteSyncState.BLOCKED
            if blocked
            else PreWriteSyncState.RETRYABLE_FAILURE
        )
        outcome = PreWriteSyncOutcome(
            state,
            error_code=typed_sync[0] if typed_sync is not None else "",
            error_type=type(exc).__name__,
            error_text=str(exc),
        )
        logger.warning(
            "Pre-write Anki sync failed before the mutation began",
            extra={
                **external_call_failure_details(exc),
                "pre_write_sync_state": state.value,
            },
        )
        error_type = (
            PreWriteSyncBlockedError if blocked else PreWriteSyncRetryableError
        )
        raise error_type(outcome) from exc
    return PreWriteSyncOutcome(PreWriteSyncState.SYNCHRONIZED)


def require_pre_write_sync_ready(outcome: PreWriteSyncOutcome) -> None:
    """Reject a failed preflight receipt at the mutation boundary."""

    if outcome.allows_mutation:
        return
    error_type = (
        PreWriteSyncBlockedError
        if outcome.state is PreWriteSyncState.BLOCKED
        else PreWriteSyncRetryableError
    )
    raise error_type(outcome)


def finish_post_write_sync(
    repository: MutationSyncRepository,
    mutation: MutationResult,
) -> MutationResult:
    """Attempt sync without converting a committed mutation into a failure."""

    if mutation.commit_state is MutationCommitState.ARMED:
        raise ValueError(
            "an armed mutation must be finalized through its sync coordinator"
        )
    if mutation.commit_state is MutationCommitState.NO_CHANGES:
        return mutation
    if not repository.sync_after_write:
        return MutationResult(
            identity=mutation.identity,
            commit_state=mutation.commit_state,
            pre_sync=mutation.pre_sync,
            sync=PostWriteSyncOutcome(PostWriteSyncState.NOT_REQUESTED),
        )
    try:
        repository.sync_full()
    except Exception as exc:
        typed_sync = _typed_sync_failure(exc)
        state = (
            PostWriteSyncState.BLOCKED
            if typed_sync is not None
            and (
                typed_sync[0] == "full_sync_required"
                or not typed_sync[1]
            )
            else PostWriteSyncState.PENDING
        )
        logger.warning(
            "Post-write Anki sync failed after the mutation committed",
            extra={
                **external_call_failure_details(exc),
                "mutation_id": mutation.identity.operation_id,
                "post_write_sync_state": state.value,
            },
        )
        return MutationResult(
            identity=mutation.identity,
            commit_state=mutation.commit_state,
            pre_sync=mutation.pre_sync,
            sync=PostWriteSyncOutcome(
                state,
                error_code=typed_sync[0] if typed_sync is not None else "",
                error_type=type(exc).__name__,
                error_text=str(exc),
            ),
        )
    return MutationResult(
        identity=mutation.identity,
        commit_state=mutation.commit_state,
        pre_sync=mutation.pre_sync,
        sync=PostWriteSyncOutcome(PostWriteSyncState.SYNCHRONIZED),
    )


def mutation_identity(operation_id: object) -> MutationIdentity:
    """Build a mutation identity from an interaction or request identifier."""

    return MutationIdentity(str(operation_id))


def _typed_sync_failure(exc: Exception) -> tuple[str, bool] | None:
    """Read the stable typed sync-error contract without infrastructure imports."""

    code = getattr(getattr(exc, "code", None), "value", None)
    retryable = getattr(exc, "retryable", None)
    if not isinstance(code, str) or not isinstance(retryable, bool):
        return None
    return code, retryable
