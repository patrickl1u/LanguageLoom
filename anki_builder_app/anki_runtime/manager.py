"""Single-process owner for serialized Anki runtime sessions."""

from __future__ import annotations

import hashlib
import logging
import math
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from anki_builder_app.external.calls import ExternalCallFailureKind
from anki_builder_app.libs.anki_connect.factory import (
    AnkiClientFactoryBuilder,
    AnkiClientProtocol,
)
from anki_builder_app.libs.anki_connect.client import AnkiConnectError
from anki_builder_app.study_targets.ports import StudyTargetRepository
from anki_builder_app.users.ports import (
    AnkiAccountRepository,
    AnkiRuntimeRepository,
)
from anki_builder_app.users.models import AnkiAccount

from .errors import AnkiBusyError, AnkiRuntimeUnavailableError, AnkiSyncError
from .models import (
    ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
    ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
    ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
    GATEWAY_READ_ONLY_ACTIONS,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncErrorCode,
    AnkiSyncMode,
    AnkiSyncResult,
    valid_server_download_collection_sync_output,
    valid_server_download_media_sync_output,
    validate_gateway_anki_action,
)
from .ports import AnkiRecoveryDestinationAuthorizationRepository

READINESS_QUEUE_TIMEOUT_SECONDS = 0.05
READINESS_ACTION_TIMEOUT_SECONDS = 2.0
PROFILE_CONTROL_MAX_BACKOFF_SECONDS = 1.0
SYNC_CONTROL_ACTION_TIMEOUT_SECONDS = 5.0
SYNC_POLL_INTERVAL_SECONDS = 0.25
SYNC_ABORT_TIMEOUT_SECONDS = 30.0
MAINTENANCE_REGISTRATION_STATUS = "maintenance"
MAINTENANCE_OPERATION_PREFIXES = ("study_target_clone_destination_",)
MAINTENANCE_OPERATION_NAMES = frozenset({ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME})
ANKI_USER_SYNC_OPERATION_NAMES = frozenset(
    {
        ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
        ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
        ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    }
)
RESET_REGISTRATION_ACTION = "ankiBuilderResetRegistration"
RESET_RECOVERY_MEDIA_ACTION = "ankiBuilderServerDownloadMediaReset"
RECOVERY_EXPORT_SYNC_STATE_ACTION = "ankiBuilderExportSyncState"
RECOVERY_MAINTENANCE_AUDIT_ACTIONS = frozenset(
    {
        "cardsInfo",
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
    }
)
RECOVERY_MAINTENANCE_SYNC_MODES = frozenset(
    {
        AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
        AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
    }
)
CLONE_SOURCE_OPERATION_NAME = "study_target_clone_source_read"
RETRYABLE_SYNC_TRANSPORT_FAILURES = frozenset(
    {
        ExternalCallFailureKind.TIMEOUT,
        ExternalCallFailureKind.UNAVAILABLE,
        ExternalCallFailureKind.TRANSPORT,
    }
)
SYNC_PHASES = frozenset(
    {
        "collection",
        "full_download",
        "media",
        "aborting",
        "complete",
        "failed",
        "cancelled",
    }
)
FULL_SYNC_BASE_PHASES = frozenset(
    {"collection", "aborting", "complete", "failed", "cancelled"}
)
ACTIVE_RECOVERY_DESTINATION_PHASES = frozenset(
    {
        "authorized",
        "destination_prepared",
        "collection_downloaded",
        "media_pending",
    }
)
ADDON_SYNC_ERROR_CODES = frozenset(
    {
        AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
        AnkiSyncErrorCode.COLLECTION_SYNC_FAILED,
        AnkiSyncErrorCode.FULL_DOWNLOAD_FAILED,
        AnkiSyncErrorCode.MEDIA_SYNC_FAILED,
        AnkiSyncErrorCode.CANCELLED,
    }
)
SYNC_MODE_PHASES = {
    AnkiSyncMode.MEDIA: frozenset(
        {"media", "aborting", "complete", "failed", "cancelled"}
    ),
    AnkiSyncMode.COLLECTION: frozenset(
        {"collection", "aborting", "complete", "failed", "cancelled"}
    ),
    AnkiSyncMode.COLLECTION_AND_MEDIA: frozenset(
        {"collection", "media", "aborting", "complete", "failed", "cancelled"}
    ),
    AnkiSyncMode.FULL_DOWNLOAD: FULL_SYNC_BASE_PHASES | {"full_download"},
    AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION: FULL_SYNC_BASE_PHASES | {"full_download"},
    AnkiSyncMode.SERVER_DOWNLOAD_MEDIA: frozenset(
        {"media", "aborting", "complete", "failed", "cancelled"}
    ),
}

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _GatewaySession:
    session_id: str
    context: AnkiOperationContext
    client: AnkiClientProtocol
    lane: "_RuntimeLane"
    lane_acquired_monotonic: float
    opened_monotonic: float
    last_used_monotonic: float
    invoke_lock: threading.Lock = field(default_factory=threading.Lock)
    in_flight: int = 0
    closing: bool = False
    close_started: bool = False


class AnkiSessionCloseResult(StrEnum):
    """State of one exact, idempotent gateway-session close request."""

    COMPLETED = "completed"
    PENDING = "pending"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class _SyncSnapshot:
    job_id: str
    operation: AnkiSyncMode
    phase: str
    terminal: bool
    result: dict[str, Any] | None
    error_code: AnkiSyncErrorCode | None
    error_message: str | None


@dataclass(slots=True)
class _Waiter:
    ticket: int
    priority: AnkiOperationPriority
    enqueued_monotonic: float


@dataclass(slots=True)
class _RuntimeLane:
    condition: threading.Condition = field(
        default_factory=lambda: threading.Condition(threading.RLock())
    )
    active_session_id: str | None = None
    next_ticket: int = 0
    waiters: list[_Waiter] = field(default_factory=list)

    def acquire(
        self,
        *,
        session_id: str,
        priority: AnkiOperationPriority,
        timeout_seconds: float,
        aging_seconds: float,
    ) -> float:
        started = time.monotonic()
        deadline = started + timeout_seconds
        with self.condition:
            waiter = _Waiter(self.next_ticket, priority, time.monotonic())
            self.next_ticket += 1
            self.waiters.append(waiter)
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AnkiBusyError(
                            "Anki is currently handling another operation; retry shortly."
                        )
                    if (
                        self.active_session_id is None
                        and self._next_waiter(aging_seconds) is waiter
                    ):
                        break
                    self.condition.wait(remaining)
                self.waiters.remove(waiter)
                self.active_session_id = session_id
                return max(0.0, time.monotonic() - started)
            except BaseException:
                if waiter in self.waiters:
                    self.waiters.remove(waiter)
                    self.condition.notify_all()
                raise

    def release(self, session_id: str) -> None:
        with self.condition:
            if self.active_session_id == session_id:
                self.active_session_id = None
                self.condition.notify_all()

    def _next_waiter(self, aging_seconds: float) -> _Waiter | None:
        if not self.waiters:
            return None
        now = time.monotonic()
        return min(
            self.waiters,
            key=lambda waiter: (
                -(
                    int(AnkiOperationPriority.INTERACTIVE)
                    if now - waiter.enqueued_monotonic >= aging_seconds
                    else int(waiter.priority)
                ),
                waiter.ticket,
            ),
        )


class AnkiRuntimeSessionManager:
    """Own all direct AnkiConnect clients and serialize them by runtime."""

    def __init__(
        self,
        *,
        runtimes: AnkiRuntimeRepository,
        accounts: AnkiAccountRepository,
        targets: StudyTargetRepository,
        recovery_destinations: AnkiRecoveryDestinationAuthorizationRepository,
        client_factories: AnkiClientFactoryBuilder,
        idle_profile_name: str,
        idle_timeout_seconds: float = 60.0,
        hard_timeout_seconds: float = 15 * 60.0,
        background_aging_seconds: float = 15.0,
        profile_switch_timeout_seconds: float = 15.0,
        profile_switch_poll_seconds: float = 0.1,
        sync_poll_interval_seconds: float = SYNC_POLL_INTERVAL_SECONDS,
        sync_abort_timeout_seconds: float = SYNC_ABORT_TIMEOUT_SECONDS,
    ) -> None:
        self.runtimes = runtimes
        self.accounts = accounts
        self.targets = targets
        self.recovery_destinations = recovery_destinations
        self.client_factories = client_factories
        self.idle_profile_name = idle_profile_name.strip()
        if not self.idle_profile_name:
            raise ValueError("idle Anki profile name is required")
        self.idle_timeout_seconds = idle_timeout_seconds
        self.hard_timeout_seconds = hard_timeout_seconds
        self.background_aging_seconds = background_aging_seconds
        if (
            not math.isfinite(profile_switch_timeout_seconds)
            or profile_switch_timeout_seconds <= 0
        ):
            raise ValueError("profile switch timeout must be positive and finite")
        if (
            not math.isfinite(profile_switch_poll_seconds)
            or profile_switch_poll_seconds <= 0
        ):
            raise ValueError("profile switch poll interval must be positive and finite")
        self.profile_switch_timeout_seconds = profile_switch_timeout_seconds
        self.profile_switch_poll_seconds = profile_switch_poll_seconds
        if (
            not math.isfinite(sync_poll_interval_seconds)
            or sync_poll_interval_seconds <= 0
        ):
            raise ValueError("sync poll interval must be positive and finite")
        if (
            not math.isfinite(sync_abort_timeout_seconds)
            or sync_abort_timeout_seconds <= 0
        ):
            raise ValueError("sync abort timeout must be positive and finite")
        self.sync_poll_interval_seconds = sync_poll_interval_seconds
        self.sync_abort_timeout_seconds = sync_abort_timeout_seconds
        self._state_lock = threading.RLock()
        self._state_changed = threading.Condition(self._state_lock)
        self._lanes: dict[str, _RuntimeLane] = {}
        self._sessions: dict[str, _GatewaySession] = {}
        self._quarantined_runtimes: dict[str, str] = {}
        self._draining = False
        self._opening_sessions = 0
        self._closing_sessions = 0

    def begin_drain(self) -> dict[str, object]:
        """Reject new work and report operations admitted before the latch."""
        with self._state_changed:
            self._draining = True
            return self._drain_status_locked()

    def drain_status(self) -> dict[str, object]:
        """Report whether all work admitted before shutdown has completed."""
        with self._state_lock:
            return self._drain_status_locked()

    def _drain_status_locked(self) -> dict[str, object]:
        active_operations = (
            self._opening_sessions
            + self._closing_sessions
            + sum(session.in_flight for session in self._sessions.values())
        )
        return {
            "draining": self._draining,
            "drained": self._draining and active_operations == 0,
            "active_operations": active_operations,
            "open_sessions": len(self._sessions),
        }

    def _ensure_accepting_work_locked(self) -> None:
        if self._draining:
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway is draining for shutdown."
            )

    def open_session(
        self,
        context: AnkiOperationContext,
        *,
        queue_timeout_seconds: float,
    ) -> str:
        """Acquire one runtime lane and load the requested user profile."""

        with self._state_changed:
            self._ensure_accepting_work_locked()
            self._opening_sessions += 1
        try:
            return self._open_admitted_session(
                context,
                queue_timeout_seconds=queue_timeout_seconds,
            )
        finally:
            with self._state_changed:
                self._opening_sessions -= 1
                self._state_changed.notify_all()

    def _open_admitted_session(
        self,
        context: AnkiOperationContext,
        *,
        queue_timeout_seconds: float,
    ) -> str:
        """Open work admitted atomically before a possible drain latch."""

        self._ensure_runtime_not_quarantined(context.runtime_id)
        runtime = self.runtimes.runtime_by_id(context.runtime_id)
        if runtime is None or not runtime.enabled:
            raise AnkiRuntimeUnavailableError(
                f"Anki runtime is unavailable: {context.runtime_id}"
            )
        self._validate_collection_binding(context)
        with self._state_lock:
            lane = self._lanes.setdefault(context.runtime_id, _RuntimeLane())
        session_id = secrets.token_urlsafe(24)
        admission_started = time.monotonic()
        lane_acquired_monotonic: float | None = None
        operation_correlation = _operation_correlation(context.operation_id)
        try:
            try:
                waited_seconds = lane.acquire(
                    session_id=session_id,
                    priority=context.priority,
                    timeout_seconds=queue_timeout_seconds,
                    aging_seconds=self.background_aging_seconds,
                )
            except AnkiBusyError:
                waited_seconds = max(0.0, time.monotonic() - admission_started)
                logger.info(
                    "Anki runtime lane admission timed out "
                    "runtime=%s operation=%s priority=%s waited_seconds=%.3f",
                    context.runtime_id,
                    operation_correlation,
                    context.priority.name.lower(),
                    waited_seconds,
                    extra={
                        "anki_runtime_id": context.runtime_id,
                        "anki_operation_correlation": operation_correlation,
                        "anki_operation_priority": int(context.priority),
                        "anki_lane_wait_seconds": round(waited_seconds, 3),
                    },
                )
                raise
            lane_acquired_monotonic = time.monotonic()
            logger.info(
                "Anki runtime lane admitted "
                "runtime=%s operation=%s priority=%s waited_seconds=%.3f",
                context.runtime_id,
                operation_correlation,
                context.priority.name.lower(),
                waited_seconds,
                extra={
                    "anki_runtime_id": context.runtime_id,
                    "anki_operation_correlation": operation_correlation,
                    "anki_operation_priority": int(context.priority),
                    "anki_lane_wait_seconds": round(waited_seconds, 3),
                },
            )
            client = self.client_factories.for_url(runtime.anki_connect_url).create()
            self._ensure_runtime_not_quarantined(context.runtime_id)
            # The account may enter maintenance while this request waits for the
            # physical runtime lane. Revalidate ownership and access after the
            # wait so a previously admitted normal request cannot slip through.
            self._validate_collection_binding(context)
            profile_control_deadline = (
                time.monotonic() + self.profile_switch_timeout_seconds
            )
            if context.profile_name is not None:
                profile_control_deadline = self._prepare_profile_switch(
                    client,
                    runtime_id=context.runtime_id,
                    deadline_monotonic=profile_control_deadline,
                )
            if context.profile_name is not None:
                action = (
                    "ankiBuilderLoadExistingProfile"
                    if context.profile_load_mode is AnkiProfileLoadMode.EXISTING_ONLY
                    else "ankiBuilderLoadUserProfile"
                )
                load_params: dict[str, object] = {
                    "profileName": context.profile_name,
                }
                if context.profile_sync_state is not None:
                    load_params["syncState"] = context.profile_sync_state
                self._invoke_profile_control(
                    client,
                    action,
                    load_params,
                    deadline_monotonic=profile_control_deadline,
                )
                self._wait_for_profile_switch(
                    client,
                    deadline_monotonic=profile_control_deadline,
                )
            now = time.monotonic()
            with self._state_lock:
                self._sessions[session_id] = _GatewaySession(
                    session_id=session_id,
                    context=context,
                    client=client,
                    lane=lane,
                    lane_acquired_monotonic=lane_acquired_monotonic,
                    opened_monotonic=now,
                    last_used_monotonic=now,
                )
        except BaseException as exc:
            lane.release(session_id)
            if not isinstance(exc, AnkiBusyError):
                held_seconds = (
                    0.0
                    if lane_acquired_monotonic is None
                    else max(0.0, time.monotonic() - lane_acquired_monotonic)
                )
                logger.warning(
                    "Anki runtime session admission failed after lane ownership "
                    "runtime=%s operation=%s priority=%s held_seconds=%.3f "
                    "cleanup_outcome=released error_type=%s",
                    context.runtime_id,
                    operation_correlation,
                    context.priority.name.lower(),
                    held_seconds,
                    type(exc).__name__,
                    extra={
                        "anki_runtime_id": context.runtime_id,
                        "anki_operation_correlation": operation_correlation,
                        "anki_operation_priority": int(context.priority),
                        "anki_lane_held_seconds": round(held_seconds, 3),
                        "anki_cleanup_outcome": "released",
                        "error_type": type(exc).__name__,
                    },
                )
            raise
        return session_id

    def _validate_collection_binding(
        self,
        context: AnkiOperationContext,
    ) -> None:
        if context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
            if context.actor_user_id is not None:
                raise PermissionError(
                    "maintenance Anki operations cannot have a user actor"
                )
            if not _is_approved_maintenance_operation(context.operation_name):
                raise PermissionError(
                    "maintenance Anki operations require an approved operator boundary"
                )
        if context.account_id is None:
            if context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
                raise PermissionError(
                    "maintenance Anki operations require an account id"
                )
            if context.profile_name is not None:
                raise PermissionError(
                    "profile-bound Anki operations require an account id"
                )
            return
        account = self.accounts.account_by_id(context.account_id)
        if account is None:
            raise LookupError(f"Anki account not found: {context.account_id}")
        if context.app_user_id is None or account.app_user_id != context.app_user_id:
            raise PermissionError(
                f"Anki account {account.account_id} is not owned by this user"
            )
        if context.profile_name != account.anki_profile_name:
            raise PermissionError(
                f"Anki account {account.account_id} belongs to another profile"
            )
        if (
            context.profile_sync_state is not None
            and context.profile_sync_state != account.required_sync_state()
        ):
            raise PermissionError(
                f"Anki account {account.account_id} sync credentials changed"
            )
        if account.registration_status == MAINTENANCE_REGISTRATION_STATUS:
            if context.access_mode is not AnkiOperationAccessMode.MAINTENANCE:
                raise PermissionError(
                    f"Anki account {account.account_id} is under maintenance"
                )
            if account.sync_status != context.maintenance_owner:
                raise PermissionError(
                    f"Anki account {account.account_id} maintenance is owned "
                    "by another operation"
                )
        elif context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
            raise PermissionError(
                f"Anki account {account.account_id} cannot enter maintenance"
            )
        elif account.registration_status == "registered":
            pass
        elif not (
            account.registration_status == "syncing"
            and context.operation_name in ANKI_USER_SYNC_OPERATION_NAMES
            and context.actor_user_id is None
            and context.priority is AnkiOperationPriority.BACKGROUND
            and context.access_mode is AnkiOperationAccessMode.NORMAL
        ):
            raise PermissionError(
                f"Anki account {account.account_id} is not registered"
            )
        if context.operation_name == ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME:
            self._validate_recovery_destination(context, account)
        elif account.anki_runtime_id != context.runtime_id:
            raise PermissionError(
                f"Anki account {account.account_id} belongs to another runtime"
            )
        if context.profile_id is None:
            return
        target = self.targets.target_by_id(context.profile_id)
        if target is None:
            raise LookupError(f"study target not found: {context.profile_id}")
        if not target.enabled:
            raise PermissionError(f"study target is disabled: {context.profile_id}")
        if (
            target.app_user_id != context.app_user_id
            or target.anki_account_id != account.account_id
        ):
            raise PermissionError(
                f"study target {target.target_id} is not owned by this account"
            )

    def _validate_recovery_destination(
        self,
        context: AnkiOperationContext,
        account: AnkiAccount,
    ) -> None:
        """Require the exact active receipt before leaving the source runtime."""

        if context.app_user_id is None:
            raise PermissionError(
                "server-download recovery requires an application user"
            )
        authorization = self.recovery_destinations.active_destination_authorization(
            context.app_user_id
        )
        if (
            context.access_mode is not AnkiOperationAccessMode.MAINTENANCE
            or context.actor_user_id is not None
            or authorization is None
            or authorization.schema_version != 2
            or authorization.phase not in ACTIVE_RECOVERY_DESTINATION_PHASES
            or authorization.app_user_id != context.app_user_id
            or authorization.operation_id != context.operation_id
            or authorization.maintenance_owner != context.maintenance_owner
            or authorization.account_id != account.account_id
            or authorization.source_runtime_id != account.anki_runtime_id
            or authorization.destination_runtime_id != context.runtime_id
            or authorization.destination_runtime_id == authorization.source_runtime_id
            or authorization.profile_name != context.profile_name
            or authorization.target_id != context.profile_id
            or account.registration_status != MAINTENANCE_REGISTRATION_STATUS
            or account.sync_status != authorization.maintenance_owner
        ):
            raise PermissionError(
                "server-download recovery requires its exact active "
                "destination authorization"
            )

    def invoke(
        self,
        session_id: str,
        action: str,
        params: Mapping[str, object] | None,
        *,
        timeout_seconds: float | None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        """Invoke one action only while its fenced gateway session is active."""

        operation_deadline = _operation_deadline(
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

        session = self._begin_use(session_id)
        lock_acquired = False
        try:
            if action.strip() == RESET_RECOVERY_MEDIA_ACTION:
                cleaned_action = RESET_RECOVERY_MEDIA_ACTION
            else:
                cleaned_action = validate_gateway_anki_action(
                    action,
                    params,
                    access_mode=session.context.access_mode,
                )
            _acquire_invoke_lock(session, deadline_monotonic=operation_deadline)
            lock_acquired = True
            self._validate_collection_binding(session.context)
            _validate_recovery_maintenance_invoke(
                session.context,
                cleaned_action,
            )
            _validate_destructive_invoke(
                session.context,
                cleaned_action,
                params,
            )
            return session.client.invoke(
                cleaned_action,
                params,
                timeout_seconds=timeout_seconds,
                deadline_monotonic=operation_deadline,
            )
        finally:
            if lock_acquired:
                session.invoke_lock.release()
            self._end_use(session)

    def sync(
        self,
        session_id: str,
        mode: AnkiSyncMode,
        *,
        reset_local_media: bool | None = None,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        """Own one asynchronous add-on sync job until its terminal snapshot."""

        if not isinstance(mode, AnkiSyncMode):
            raise ValueError("sync mode must be an AnkiSyncMode")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("sync timeout must be positive and finite")
        session = self._begin_use(session_id)
        if session.context.access_mode is AnkiOperationAccessMode.READ_ONLY:
            self._end_use(session)
            raise ValueError("read-only Anki sessions cannot synchronize")
        job_id = secrets.token_urlsafe(24)
        deadline = time.monotonic() + timeout_seconds
        snapshot: _SyncSnapshot | None = None
        lock_acquired = False
        try:
            try:
                _acquire_invoke_lock(session, deadline_monotonic=deadline)
                lock_acquired = True
            except AnkiRuntimeUnavailableError as exc:
                raise AnkiSyncError(
                    job_id=job_id,
                    mode=mode,
                    code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
                    message="Anki sync deadline elapsed before execution.",
                    retryable=True,
                ) from exc
            try:
                # Recovery can commit the account maintenance fence after this
                # session was opened but before its first sync action. Check the
                # canonical binding under the per-session invocation lock so a
                # stale normal session cannot start remote synchronization.
                self._validate_collection_binding(session.context)
                _authorize_sync_mode(
                    session,
                    mode,
                    deadline_monotonic=deadline,
                )
                start_action, start_params = _sync_start_request(
                    mode,
                    job_id,
                    reset_local_media=reset_local_media,
                )
                while snapshot is None and time.monotonic() < deadline:
                    try:
                        snapshot = self._invoke_sync_control(
                            session.client,
                            action=start_action,
                            params=start_params,
                            job_id=job_id,
                            expected_mode=mode,
                            deadline_monotonic=deadline,
                        )
                    except AnkiConnectError as exc:
                        if not _is_retryable_sync_transport(exc):
                            self._recover_job_after_rejected_start(
                                session,
                                rejected_job_id=job_id,
                                rejected_mode=mode,
                            )
                            raise AnkiSyncError(
                                job_id=job_id,
                                mode=mode,
                                code=AnkiSyncErrorCode.START_REJECTED,
                                message=str(exc),
                                retryable=False,
                            ) from exc
                        self._sleep_until_next_sync_poll(deadline)

                while snapshot is not None and not snapshot.terminal:
                    if time.monotonic() >= deadline:
                        break
                    self._sleep_until_next_sync_poll(deadline)
                    try:
                        snapshot = self._invoke_sync_control(
                            session.client,
                            action="ankiBuilderSyncStatus",
                            params={"jobId": job_id},
                            job_id=job_id,
                            expected_mode=mode,
                            deadline_monotonic=deadline,
                        )
                    except (AnkiConnectError, AnkiRuntimeUnavailableError):
                        continue

                if snapshot is not None and snapshot.terminal:
                    return _terminal_sync_result(snapshot, mode)
                if snapshot is None:
                    return self._resolve_unconfirmed_sync_start(
                        session,
                        job_id=job_id,
                        mode=mode,
                    )
                return self._abort_timed_out_sync(
                    session,
                    snapshot=snapshot,
                )
            finally:
                session.invoke_lock.release()
                lock_acquired = False
        finally:
            if lock_acquired:
                session.invoke_lock.release()
            self._end_use(session)

    def close_session(self, session_id: str) -> AnkiSessionCloseResult:
        """Request exact session cleanup without racing an admitted operation."""

        with self._state_changed:
            session = self._sessions.get(session_id)
            if session is None:
                return AnkiSessionCloseResult.MISSING
            if session.closing:
                return AnkiSessionCloseResult.PENDING
            session.closing = True
            if session.in_flight:
                held_seconds = max(
                    0.0,
                    time.monotonic() - session.lane_acquired_monotonic,
                )
                operation_correlation = _operation_correlation(
                    session.context.operation_id
                )
                logger.info(
                    "Anki runtime session close deferred "
                    "runtime=%s operation=%s priority=%s held_seconds=%.3f "
                    "cleanup_outcome=pending cleanup_type=deferred in_flight=%d",
                    session.context.runtime_id,
                    operation_correlation,
                    session.context.priority.name.lower(),
                    held_seconds,
                    session.in_flight,
                    extra={
                        "anki_runtime_id": session.context.runtime_id,
                        "anki_operation_correlation": operation_correlation,
                        "anki_operation_priority": int(session.context.priority),
                        "anki_lane_held_seconds": round(held_seconds, 3),
                        "anki_cleanup_outcome": "pending",
                        "anki_cleanup_type": "deferred",
                        "anki_in_flight_operations": session.in_flight,
                    },
                )
                self._state_changed.notify_all()
                return AnkiSessionCloseResult.PENDING
            self._start_session_close_locked(session)

        self._finalize_session_close(session)
        return AnkiSessionCloseResult.COMPLETED

    def expire_abandoned_sessions(self) -> tuple[str, ...]:
        """Release inactive sessions and return their ids."""

        now = time.monotonic()
        with self._state_lock:
            expired = [
                (session_id, session)
                for session_id, session in self._sessions.items()
                if session.in_flight == 0
                and (
                    now - session.last_used_monotonic >= self.idle_timeout_seconds
                    or (
                        not _has_extended_operator_lease(session.context)
                        and now - session.opened_monotonic >= self.hard_timeout_seconds
                    )
                )
            ]
        completed: list[str] = []
        for session_id, session in expired:
            try:
                result = self.close_session(session_id)
            except Exception as exc:
                held_seconds = max(
                    0.0,
                    time.monotonic() - session.lane_acquired_monotonic,
                )
                operation_correlation = _operation_correlation(
                    session.context.operation_id
                )
                logger.warning(
                    "Anki abandoned-session cleanup failed "
                    "runtime=%s operation=%s priority=%s held_seconds=%.3f "
                    "cleanup_outcome=failed cleanup_type=reaper error_type=%s",
                    session.context.runtime_id,
                    operation_correlation,
                    session.context.priority.name.lower(),
                    held_seconds,
                    type(exc).__name__,
                    extra={
                        "anki_runtime_id": session.context.runtime_id,
                        "anki_operation_correlation": operation_correlation,
                        "anki_operation_priority": int(session.context.priority),
                        "anki_lane_held_seconds": round(held_seconds, 3),
                        "anki_cleanup_outcome": "failed",
                        "anki_cleanup_type": "reaper",
                        "error_type": type(exc).__name__,
                    },
                )
                continue
            if result is AnkiSessionCloseResult.COMPLETED:
                completed.append(session_id)
        return tuple(completed)

    def runtime_readiness(self, runtime_id: str) -> str:
        """Validate one runtime without disrupting an active user operation."""

        with self._state_lock:
            if self._draining:
                return "unavailable"
        if self._runtime_is_quarantined(runtime_id):
            return "unavailable"
        session_id: str | None = None
        deadline = time.monotonic() + READINESS_ACTION_TIMEOUT_SECONDS
        try:
            session_id = self.open_session(
                AnkiOperationContext(
                    operation_id=f"readiness-{secrets.token_urlsafe(8)}",
                    operation_name="runtime_readiness",
                    runtime_id=runtime_id,
                    profile_name=None,
                    account_id=None,
                    app_user_id=None,
                    actor_user_id=None,
                    profile_id=None,
                    priority=AnkiOperationPriority.BACKGROUND,
                    unload_on_close=False,
                ),
                queue_timeout_seconds=READINESS_QUEUE_TIMEOUT_SECONDS,
            )
            self.invoke(
                session_id,
                "version",
                None,
                timeout_seconds=READINESS_ACTION_TIMEOUT_SECONDS,
                deadline_monotonic=deadline,
            )
            self.invoke(
                session_id,
                "ankiBuilderListProfiles",
                None,
                timeout_seconds=READINESS_ACTION_TIMEOUT_SECONDS,
                deadline_monotonic=deadline,
            )
        except AnkiBusyError:
            return "busy"
        except Exception:
            logger.warning(
                "Anki runtime readiness failed",
                exc_info=True,
                extra={"anki_runtime_id": runtime_id},
            )
            return "unavailable"
        finally:
            if session_id is not None:
                self.close_session(session_id)
        return "ready"

    def _abort_timed_out_sync(
        self,
        session: _GatewaySession,
        *,
        snapshot: _SyncSnapshot,
    ) -> AnkiSyncResult:
        job_id = snapshot.job_id
        mode = snapshot.operation
        abort_deadline = time.monotonic() + self.sync_abort_timeout_seconds
        try:
            snapshot = self._invoke_sync_control(
                session.client,
                action="ankiBuilderSyncAbort",
                params={"jobId": job_id},
                job_id=job_id,
                expected_mode=mode,
                deadline_monotonic=abort_deadline,
            )
        except (AnkiConnectError, AnkiRuntimeUnavailableError):
            logger.warning(
                "Anki sync abort request failed; polling for terminal state",
                exc_info=True,
                extra={"anki_runtime_id": session.context.runtime_id},
            )

        while True:
            if snapshot is not None and snapshot.terminal:
                if snapshot.phase == "complete":
                    return _terminal_sync_result(snapshot, mode)
                if snapshot.phase == "failed":
                    return _terminal_sync_result(snapshot, mode)
                raise AnkiSyncError(
                    job_id=job_id,
                    mode=mode,
                    code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
                    message="Anki sync exceeded its deadline and was cancelled.",
                    retryable=True,
                )
            if time.monotonic() >= abort_deadline:
                break
            self._sleep_until_next_sync_poll(abort_deadline)
            try:
                snapshot = self._invoke_sync_control(
                    session.client,
                    action="ankiBuilderSyncStatus",
                    params={"jobId": job_id},
                    job_id=job_id,
                    expected_mode=mode,
                    deadline_monotonic=abort_deadline,
                )
            except (AnkiConnectError, AnkiRuntimeUnavailableError):
                continue

        self._quarantine_runtime(
            session.context.runtime_id,
            reason="sync abort did not reach a terminal state",
        )
        raise AnkiSyncError(
            job_id=job_id,
            mode=mode,
            code=AnkiSyncErrorCode.ABORT_FAILED,
            message=(
                "Anki sync could not be stopped safely; the runtime is quarantined."
            ),
            retryable=False,
            runtime_quarantined=True,
        )

    def _resolve_unconfirmed_sync_start(
        self,
        session: _GatewaySession,
        *,
        job_id: str,
        mode: AnkiSyncMode,
    ) -> AnkiSyncResult:
        """Inspect before aborting when every start response was lost."""

        inspection_deadline = time.monotonic() + self.sync_abort_timeout_seconds
        try:
            current = self._invoke_current_sync(
                session.client,
                deadline_monotonic=inspection_deadline,
            )
        except (AnkiConnectError, AnkiRuntimeUnavailableError) as exc:
            self._quarantine_runtime(
                session.context.runtime_id,
                reason="sync start could not be confirmed or safely inspected",
            )
            raise AnkiSyncError(
                job_id=job_id,
                mode=mode,
                code=AnkiSyncErrorCode.ABORT_FAILED,
                message=(
                    "Anki sync start could not be confirmed; the runtime is "
                    "quarantined."
                ),
                retryable=False,
                runtime_quarantined=True,
            ) from exc

        if current is not None and not current.terminal:
            if current.job_id == job_id and current.operation is mode:
                return self._abort_timed_out_sync(session, snapshot=current)
            self._recover_orphaned_sync(
                session.client,
                runtime_id=session.context.runtime_id,
                snapshot=current,
            )
        elif (
            current is not None
            and current.job_id == job_id
            and current.operation is mode
        ):
            return _terminal_sync_result(current, mode)

        raise AnkiSyncError(
            job_id=job_id,
            mode=mode,
            code=AnkiSyncErrorCode.DEADLINE_EXCEEDED,
            message="Anki sync start did not complete before its deadline.",
            retryable=True,
        )

    def _recover_job_after_rejected_start(
        self,
        session: _GatewaySession,
        *,
        rejected_job_id: str,
        rejected_mode: AnkiSyncMode,
    ) -> None:
        """Clear a known active job after a definitive start rejection."""

        inspection_deadline = time.monotonic() + self.sync_abort_timeout_seconds
        try:
            current = self._invoke_current_sync(
                session.client,
                deadline_monotonic=inspection_deadline,
            )
        except (AnkiConnectError, AnkiRuntimeUnavailableError) as exc:
            self._quarantine_runtime(
                session.context.runtime_id,
                reason="rejected sync start left runtime state uninspectable",
            )
            raise AnkiSyncError(
                job_id=rejected_job_id,
                mode=rejected_mode,
                code=AnkiSyncErrorCode.ABORT_FAILED,
                message=(
                    "Anki rejected sync startup and its active state could not "
                    "be inspected; the runtime is quarantined."
                ),
                retryable=False,
                runtime_quarantined=True,
            ) from exc
        if current is not None and not current.terminal:
            self._recover_orphaned_sync(
                session.client,
                runtime_id=session.context.runtime_id,
                snapshot=current,
            )

    def _prepare_profile_switch(
        self,
        client: AnkiClientProtocol,
        *,
        runtime_id: str,
        deadline_monotonic: float,
    ) -> float:
        """Recover an add-on job orphaned by a prior gateway process."""

        if self._profile_switch_ready(
            client,
            deadline_monotonic=deadline_monotonic,
        ):
            return deadline_monotonic
        current = self._invoke_current_sync(
            client,
            deadline_monotonic=deadline_monotonic,
        )
        if current is not None and not current.terminal:
            self._recover_orphaned_sync(
                client,
                runtime_id=runtime_id,
                snapshot=current,
            )
            deadline_monotonic = time.monotonic() + self.profile_switch_timeout_seconds
        self._wait_for_profile_switch(
            client,
            deadline_monotonic=deadline_monotonic,
        )
        return deadline_monotonic

    def _recover_orphaned_sync(
        self,
        client: AnkiClientProtocol,
        *,
        runtime_id: str,
        snapshot: _SyncSnapshot,
    ) -> None:
        abort_deadline = time.monotonic() + self.sync_abort_timeout_seconds
        try:
            snapshot = self._invoke_sync_control(
                client,
                action="ankiBuilderSyncAbort",
                params={"jobId": snapshot.job_id},
                job_id=snapshot.job_id,
                expected_mode=snapshot.operation,
                deadline_monotonic=abort_deadline,
            )
        except (AnkiConnectError, AnkiRuntimeUnavailableError):
            logger.warning(
                "Orphaned Anki sync abort request failed; checking job state",
                exc_info=True,
                extra={"anki_runtime_id": runtime_id},
            )

        while not snapshot.terminal and time.monotonic() < abort_deadline:
            self._sleep_until_next_sync_poll(abort_deadline)
            try:
                snapshot = self._invoke_sync_control(
                    client,
                    action="ankiBuilderSyncStatus",
                    params={"jobId": snapshot.job_id},
                    job_id=snapshot.job_id,
                    expected_mode=snapshot.operation,
                    deadline_monotonic=abort_deadline,
                )
            except (AnkiConnectError, AnkiRuntimeUnavailableError):
                continue
        if snapshot.terminal:
            return

        self._quarantine_runtime(
            runtime_id,
            reason="orphaned sync abort did not reach a terminal state",
        )
        raise AnkiRuntimeUnavailableError(
            "An orphaned Anki sync could not be stopped safely; the runtime is "
            "quarantined."
        )

    def _invoke_current_sync(
        self,
        client: AnkiClientProtocol,
        *,
        deadline_monotonic: float,
    ) -> _SyncSnapshot | None:
        value = self._invoke_profile_control(
            client,
            "ankiBuilderSyncCurrent",
            None,
            deadline_monotonic=deadline_monotonic,
        )
        return _parse_current_sync_snapshot(value)

    def _invoke_sync_control(
        self,
        client: AnkiClientProtocol,
        *,
        action: str,
        params: Mapping[str, object],
        job_id: str,
        expected_mode: AnkiSyncMode,
        deadline_monotonic: float,
    ) -> _SyncSnapshot:
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise AnkiRuntimeUnavailableError(
                f"Anki sync control deadline elapsed before {action}"
            )
        value = client.invoke(
            action,
            params,
            timeout_seconds=min(SYNC_CONTROL_ACTION_TIMEOUT_SECONDS, remaining),
            deadline_monotonic=deadline_monotonic,
        )
        return _parse_sync_snapshot(
            value,
            job_id=job_id,
            expected_mode=expected_mode,
        )

    def _sleep_until_next_sync_poll(self, deadline_monotonic: float) -> None:
        remaining = deadline_monotonic - time.monotonic()
        if remaining > 0:
            time.sleep(min(self.sync_poll_interval_seconds, remaining))

    def _runtime_is_quarantined(self, runtime_id: str) -> bool:
        with self._state_lock:
            return runtime_id in self._quarantined_runtimes

    def _ensure_runtime_not_quarantined(self, runtime_id: str) -> None:
        with self._state_lock:
            reason = self._quarantined_runtimes.get(runtime_id)
        if reason is not None:
            raise AnkiRuntimeUnavailableError(
                f"Anki runtime is quarantined: {runtime_id} ({reason})"
            )

    def _quarantine_runtime(self, runtime_id: str, *, reason: str) -> None:
        with self._state_lock:
            self._quarantined_runtimes[runtime_id] = reason
        logger.error(
            "Anki runtime quarantined",
            extra={"anki_runtime_id": runtime_id, "reason": reason},
        )

    def _wait_for_profile_switch(
        self,
        client: AnkiClientProtocol,
        *,
        deadline_monotonic: float,
    ) -> None:
        while True:
            if self._profile_switch_ready(
                client,
                deadline_monotonic=deadline_monotonic,
            ):
                return
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0:
                raise AnkiRuntimeUnavailableError(
                    "Anki did not finish its background work before the "
                    "profile-switch deadline."
                )
            time.sleep(min(self.profile_switch_poll_seconds, remaining))

    def _profile_switch_ready(
        self,
        client: AnkiClientProtocol,
        *,
        deadline_monotonic: float,
    ) -> bool:
        status = self._invoke_profile_control(
            client,
            "ankiBuilderProfileSwitchStatus",
            None,
            deadline_monotonic=deadline_monotonic,
        )
        if not isinstance(status, Mapping) or not isinstance(
            status.get("ready"),
            bool,
        ):
            raise AnkiRuntimeUnavailableError(
                "Anki returned an invalid profile-switch readiness state."
            )
        return status["ready"]

    def _invoke_profile_control(
        self,
        client: AnkiClientProtocol,
        action: str,
        params: Mapping[str, object] | None,
        *,
        deadline_monotonic: float,
    ) -> Any:
        """Retry only idempotent profile-control actions within one deadline."""

        attempt = 0
        delay = min(self.profile_switch_poll_seconds, PROFILE_CONTROL_MAX_BACKOFF_SECONDS)
        while True:
            if time.monotonic() >= deadline_monotonic:
                raise AnkiRuntimeUnavailableError(
                    f"Anki profile control action exceeded its deadline: {action}"
                )
            attempt += 1
            try:
                return client.invoke(
                    action,
                    params,
                    deadline_monotonic=deadline_monotonic,
                )
            except AnkiConnectError as exc:
                remaining = deadline_monotonic - time.monotonic()
                if (
                    not exc.retryable
                    or remaining <= 0
                ):
                    raise AnkiRuntimeUnavailableError(
                        f"Anki profile control action failed: {action}"
                    ) from exc
                logger.warning(
                    "Retrying idempotent Anki profile control action",
                    extra={
                        "anki_action": action,
                        "attempt": attempt,
                        "remaining_seconds": round(remaining, 3),
                    },
                )
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, PROFILE_CONTROL_MAX_BACKOFF_SECONDS)

    def _begin_use(self, session_id: str) -> _GatewaySession:
        with self._state_changed:
            self._ensure_accepting_work_locked()
            session = self._sessions.get(session_id)
            if session is None:
                raise AnkiRuntimeUnavailableError(
                    "Anki runtime session is missing or expired."
                )
            if session.closing:
                raise AnkiRuntimeUnavailableError("Anki runtime session is closing.")
            if session.lane.active_session_id != session_id:
                raise AnkiRuntimeUnavailableError(
                    "Anki runtime session no longer owns its lane."
                )
            reason = self._quarantined_runtimes.get(session.context.runtime_id)
            if reason is not None:
                raise AnkiRuntimeUnavailableError(
                    "Anki runtime is quarantined: "
                    f"{session.context.runtime_id} ({reason})"
                )
            now = time.monotonic()
            if now - session.last_used_monotonic >= self.idle_timeout_seconds or (
                not _has_extended_operator_lease(session.context)
                and now - session.opened_monotonic >= self.hard_timeout_seconds
            ):
                raise AnkiRuntimeUnavailableError("Anki runtime session expired.")
            session.in_flight += 1
            session.last_used_monotonic = now
            return session

    def _end_use(self, session: _GatewaySession) -> None:
        finalize_close = False
        with self._state_changed:
            session.in_flight -= 1
            session.last_used_monotonic = time.monotonic()
            if session.closing and session.in_flight == 0:
                self._start_session_close_locked(session)
                finalize_close = True
            self._state_changed.notify_all()
        if not finalize_close:
            return
        try:
            self._finalize_session_close(session)
        except BaseException as exc:
            held_seconds = max(
                0.0,
                time.monotonic() - session.lane_acquired_monotonic,
            )
            operation_correlation = _operation_correlation(session.context.operation_id)
            logger.warning(
                "Deferred Anki runtime session cleanup failed "
                "runtime=%s operation=%s priority=%s held_seconds=%.3f "
                "cleanup_outcome=failed cleanup_type=deferred error_type=%s",
                session.context.runtime_id,
                operation_correlation,
                session.context.priority.name.lower(),
                held_seconds,
                type(exc).__name__,
                extra={
                    "anki_runtime_id": session.context.runtime_id,
                    "anki_operation_correlation": operation_correlation,
                    "anki_operation_priority": int(session.context.priority),
                    "anki_lane_held_seconds": round(held_seconds, 3),
                    "anki_cleanup_outcome": "failed",
                    "anki_cleanup_type": "deferred",
                    "error_type": type(exc).__name__,
                },
            )

    def _start_session_close_locked(self, session: _GatewaySession) -> None:
        if session.close_started or session.in_flight:
            raise RuntimeError("Anki runtime session cannot begin final cleanup")
        session.close_started = True
        self._closing_sessions += 1

    def _finalize_session_close(self, session: _GatewaySession) -> None:
        unload_profile = (
            session.context.unload_on_close
            and not self._draining
            and not self._runtime_is_quarantined(session.context.runtime_id)
        )
        cleanup_error_type = "none"
        try:
            if unload_profile:
                profile_control_deadline = (
                    time.monotonic() + self.profile_switch_timeout_seconds
                )
                self._wait_for_profile_switch(
                    session.client,
                    deadline_monotonic=profile_control_deadline,
                )
                self._invoke_profile_control(
                    session.client,
                    "ankiBuilderUnloadToIdle",
                    {"profileName": self.idle_profile_name},
                    deadline_monotonic=profile_control_deadline,
                )
                self._wait_for_profile_switch(
                    session.client,
                    deadline_monotonic=profile_control_deadline,
                )
        except BaseException as exc:
            cleanup_error_type = type(exc).__name__
            raise
        finally:
            session.lane.release(session.session_id)
            held_seconds = max(
                0.0,
                time.monotonic() - session.lane_acquired_monotonic,
            )
            with self._state_changed:
                if self._sessions.get(session.session_id) is session:
                    del self._sessions[session.session_id]
                self._closing_sessions -= 1
                self._state_changed.notify_all()
            operation_correlation = _operation_correlation(session.context.operation_id)
            cleanup_outcome = "completed" if cleanup_error_type == "none" else "failed"
            cleanup_type = "profile_unload" if unload_profile else "lane_release"
            logger.info(
                "Anki runtime session ownership released "
                "runtime=%s operation=%s priority=%s held_seconds=%.3f "
                "cleanup_outcome=%s cleanup_type=%s error_type=%s",
                session.context.runtime_id,
                operation_correlation,
                session.context.priority.name.lower(),
                held_seconds,
                cleanup_outcome,
                cleanup_type,
                cleanup_error_type,
                extra={
                    "anki_runtime_id": session.context.runtime_id,
                    "anki_operation_correlation": operation_correlation,
                    "anki_operation_priority": int(session.context.priority),
                    "anki_lane_held_seconds": round(held_seconds, 3),
                    "anki_cleanup_outcome": cleanup_outcome,
                    "anki_cleanup_type": cleanup_type,
                    "error_type": cleanup_error_type,
                },
            )


def _is_approved_maintenance_operation(operation_name: str) -> bool:
    return operation_name in MAINTENANCE_OPERATION_NAMES or operation_name.startswith(
        MAINTENANCE_OPERATION_PREFIXES
    )


def _operation_correlation(operation_id: str) -> str:
    """Return a stable content-free correlation token for runtime logs."""

    return f"sha256:{hashlib.sha256(operation_id.encode('utf-8')).hexdigest()}"


def _validate_destructive_invoke(
    context: AnkiOperationContext,
    action: str,
    params: Mapping[str, object] | None,
) -> None:
    """Allow destructive local resets only at their exact fenced boundaries."""

    if _contains_action(action, params, RESET_RECOVERY_MEDIA_ACTION):
        if (
            action != RESET_RECOVERY_MEDIA_ACTION
            or params
            or context.access_mode is not AnkiOperationAccessMode.MAINTENANCE
            or context.operation_name != ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME
        ):
            raise ValueError(
                "recovery media reset requires its standalone maintenance boundary"
            )
        return
    if not _contains_action(action, params, RESET_REGISTRATION_ACTION):
        return
    if action != RESET_REGISTRATION_ACTION or params:
        raise ValueError("registration reset must be a standalone gateway operation")
    if _is_registration_reset_context(context):
        return
    raise ValueError("registration reset requires an isolated registration runtime")


def _validate_recovery_maintenance_invoke(
    context: AnkiOperationContext,
    action: str,
) -> None:
    """Limit recovery maintenance to its exact local and audit capabilities."""

    if not _is_recovery_maintenance_context(context):
        return
    if action == RESET_RECOVERY_MEDIA_ACTION:
        return
    if action == RECOVERY_EXPORT_SYNC_STATE_ACTION:
        return
    if (
        action in RECOVERY_MAINTENANCE_AUDIT_ACTIONS
        and action in GATEWAY_READ_ONLY_ACTIONS
    ):
        return
    raise ValueError(
        f"action {action!r} is not allowed in server-download recovery maintenance"
    )


def _contains_action(
    action: str,
    params: Mapping[str, object] | None,
    expected_action: str,
) -> bool:
    pending: list[tuple[str, object]] = [(action, params)]
    visited_multi_params: set[int] = set()
    while pending:
        candidate, candidate_params = pending.pop()
        if candidate.strip() == expected_action:
            return True
        if candidate.strip() != "multi" or not isinstance(candidate_params, Mapping):
            continue
        params_id = id(candidate_params)
        if params_id in visited_multi_params:
            continue
        visited_multi_params.add(params_id)
        actions = candidate_params.get("actions")
        if not isinstance(actions, list):
            continue
        for nested in actions:
            if not isinstance(nested, Mapping):
                continue
            nested_action = nested.get("action")
            if isinstance(nested_action, str) and nested_action.strip():
                pending.append((nested_action, nested.get("params")))
    return False


def _is_registration_reset_context(context: AnkiOperationContext) -> bool:
    return (
        context.access_mode is AnkiOperationAccessMode.NORMAL
        and context.runtime_id.startswith("registration:")
        and context.account_id is None
        and context.profile_name is None
        and context.profile_id is None
    )


def _authorize_sync_mode(
    session: _GatewaySession,
    mode: AnkiSyncMode,
    *,
    deadline_monotonic: float,
) -> None:
    """Fence destructive collection replacement inside the owned runtime lane."""

    context = session.context
    is_recovery_maintenance = _is_recovery_maintenance_context(context)
    if is_recovery_maintenance:
        if mode not in RECOVERY_MAINTENANCE_SYNC_MODES:
            raise ValueError(
                "server-download recovery maintenance permits only dedicated "
                "server-download sync modes"
            )
        return
    if mode in RECOVERY_MAINTENANCE_SYNC_MODES:
        raise ValueError("server-download modes require recovery maintenance access")
    if mode is not AnkiSyncMode.FULL_DOWNLOAD:
        return
    if not (
        context.access_mode is AnkiOperationAccessMode.NORMAL
        and context.operation_name == ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME
        and context.actor_user_id is None
        and context.priority is AnkiOperationPriority.BACKGROUND
        and context.account_id is not None
        and context.app_user_id is not None
        and context.profile_name is not None
    ):
        raise ValueError("full download requires an empty account-sync profile")
    note_ids = session.client.invoke(
        "findNotes",
        {"query": ""},
        timeout_seconds=SYNC_CONTROL_ACTION_TIMEOUT_SECONDS,
        deadline_monotonic=deadline_monotonic,
    )
    if not isinstance(note_ids, list):
        raise AnkiRuntimeUnavailableError(
            "Anki returned an invalid collection inventory before full download"
        )
    if note_ids:
        raise ValueError(
            "full download is refused because the account-sync profile is not empty"
        )


def _is_recovery_maintenance_context(context: AnkiOperationContext) -> bool:
    return (
        context.access_mode is AnkiOperationAccessMode.MAINTENANCE
        and context.operation_name == ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME
    )


def _has_extended_operator_lease(context: AnkiOperationContext) -> bool:
    """Keep an active clone session alive while retaining idle crash recovery."""

    if context.actor_user_id is not None:
        return False
    if context.access_mode is AnkiOperationAccessMode.MAINTENANCE:
        return _is_approved_maintenance_operation(context.operation_name)
    return (
        context.access_mode is AnkiOperationAccessMode.READ_ONLY
        and context.operation_name
        in {
            CLONE_SOURCE_OPERATION_NAME,
            ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
        }
    )


def _sync_start_request(
    mode: AnkiSyncMode,
    job_id: str,
    *,
    reset_local_media: bool | None = None,
) -> tuple[str, dict[str, object]]:
    if mode is not AnkiSyncMode.SERVER_DOWNLOAD_MEDIA and reset_local_media is not None:
        raise ValueError(
            "local media reset is only valid for server-download media sync"
        )
    if mode is AnkiSyncMode.FULL_DOWNLOAD:
        return "ankiBuilderFullDownloadStart", {"jobId": job_id}
    if mode is AnkiSyncMode.MEDIA:
        return "ankiBuilderMediaSyncStart", {"jobId": job_id}
    if mode is AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION:
        return "ankiBuilderServerDownloadCollectionStart", {"jobId": job_id}
    if mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
        if reset_local_media is not False:
            raise ValueError(
                "server-download media sync requires reset_local_media=false"
            )
        return (
            "ankiBuilderServerDownloadMediaStart",
            {
                "jobId": job_id,
                "resetLocalMedia": reset_local_media,
            },
        )
    return (
        "ankiBuilderSyncStart",
        {
            "jobId": job_id,
            "syncMedia": mode is AnkiSyncMode.COLLECTION_AND_MEDIA,
        },
    )


def _operation_deadline(
    *,
    timeout_seconds: float | None,
    deadline_monotonic: float | None,
) -> float | None:
    deadlines: list[float] = []
    if timeout_seconds is not None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Anki invocation timeout must be positive and finite")
        deadlines.append(time.monotonic() + timeout_seconds)
    if deadline_monotonic is not None:
        if not math.isfinite(deadline_monotonic):
            raise ValueError("Anki invocation deadline must be finite")
        deadlines.append(deadline_monotonic)
    return min(deadlines) if deadlines else None


def _acquire_invoke_lock(
    session: _GatewaySession,
    *,
    deadline_monotonic: float | None,
) -> None:
    if deadline_monotonic is None:
        session.invoke_lock.acquire()
        return
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0 or not session.invoke_lock.acquire(timeout=remaining):
        raise AnkiRuntimeUnavailableError(
            "Anki invocation deadline elapsed before execution."
        )
    if time.monotonic() >= deadline_monotonic:
        session.invoke_lock.release()
        raise AnkiRuntimeUnavailableError(
            "Anki invocation deadline elapsed before execution."
        )


def _is_retryable_sync_transport(exc: AnkiConnectError) -> bool:
    return exc.retryable and exc.kind in RETRYABLE_SYNC_TRANSPORT_FAILURES


def _parse_current_sync_snapshot(value: object) -> _SyncSnapshot | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise AnkiRuntimeUnavailableError(
            "Anki returned an invalid current sync snapshot"
        )
    job_id = value.get("job_id")
    operation = value.get("operation")
    if not isinstance(job_id, str) or not job_id.strip():
        raise AnkiRuntimeUnavailableError(
            "Anki returned an invalid current sync job id"
        )
    if not isinstance(operation, str):
        raise AnkiRuntimeUnavailableError(
            "Anki returned an invalid current sync operation"
        )
    try:
        mode = AnkiSyncMode(operation)
    except ValueError as exc:
        raise AnkiRuntimeUnavailableError(
            "Anki returned an unknown current sync operation"
        ) from exc
    return _parse_sync_snapshot(
        value,
        job_id=job_id,
        expected_mode=mode,
    )


def _parse_sync_snapshot(
    value: object,
    *,
    job_id: str,
    expected_mode: AnkiSyncMode,
) -> _SyncSnapshot:
    if not isinstance(value, Mapping):
        raise AnkiRuntimeUnavailableError("Anki returned an invalid sync snapshot")
    raw_job_id = value.get("job_id")
    raw_operation = value.get("operation")
    phase = value.get("phase")
    terminal = value.get("terminal")
    result = value.get("result")
    error = value.get("error")
    if raw_job_id != job_id or raw_operation != expected_mode.value:
        raise AnkiRuntimeUnavailableError("Anki returned a mismatched sync snapshot")
    if not isinstance(phase, str) or phase not in SYNC_PHASES:
        raise AnkiRuntimeUnavailableError("Anki returned an invalid sync phase")
    if phase not in SYNC_MODE_PHASES[expected_mode]:
        raise AnkiRuntimeUnavailableError(
            "Anki returned a sync phase that does not match its operation"
        )
    if not isinstance(terminal, bool):
        raise AnkiRuntimeUnavailableError("Anki returned an invalid sync terminal flag")
    if result is not None and not isinstance(result, Mapping):
        raise AnkiRuntimeUnavailableError("Anki returned an invalid sync result")
    error_code: AnkiSyncErrorCode | None = None
    error_message: str | None = None
    if error is not None:
        if not isinstance(error, Mapping):
            raise AnkiRuntimeUnavailableError("Anki returned an invalid sync error")
        raw_code = error.get("code")
        raw_message = error.get("message")
        if not isinstance(raw_code, str) or not isinstance(raw_message, str):
            raise AnkiRuntimeUnavailableError("Anki returned an invalid sync error")
        try:
            error_code = AnkiSyncErrorCode(raw_code)
        except ValueError as exc:
            raise AnkiRuntimeUnavailableError(
                "Anki returned an unknown sync error code"
            ) from exc
        if error_code not in ADDON_SYNC_ERROR_CODES:
            raise AnkiRuntimeUnavailableError(
                "Anki returned a gateway-owned sync error code"
            )
        if not raw_message.strip():
            raise AnkiRuntimeUnavailableError("Anki returned an empty sync error")
        error_message = raw_message
    if terminal:
        if phase == "complete":
            if result is None or error is not None:
                raise AnkiRuntimeUnavailableError(
                    "Anki returned an inconsistent completed sync snapshot"
                )
            result_mode = result.get("mode")
            sync_output = result.get("sync_output")
            if not isinstance(sync_output, Mapping):
                valid_result = False
            elif expected_mode is AnkiSyncMode.MEDIA:
                valid_result = (
                    set(result) == {"mode", "sync_output"}
                    and result_mode == "media"
                    and not sync_output
                )
            elif expected_mode is AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION:
                valid_result = (
                    set(result) == {"mode", "sync_output"}
                    and result_mode == "server_download_collection"
                    and valid_server_download_collection_sync_output(sync_output)
                )
            elif expected_mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
                valid_result = (
                    set(result) == {"mode", "sync_output"}
                    and result_mode == "server_download_media"
                    and valid_server_download_media_sync_output(
                        sync_output,
                        reset_local_media=False,
                    )
                )
            else:
                valid_result = result_mode in {"normal", "full_download"} and not (
                    result_mode == "full_download"
                    and expected_mode is not AnkiSyncMode.FULL_DOWNLOAD
                )
            if not valid_result:
                raise AnkiRuntimeUnavailableError(
                    "Anki returned an invalid completed sync result"
                )
        elif phase in {"failed", "cancelled"}:
            if result is not None or error is None:
                raise AnkiRuntimeUnavailableError(
                    "Anki returned an inconsistent failed sync snapshot"
                )
            if (phase == "cancelled") != (error_code is AnkiSyncErrorCode.CANCELLED):
                raise AnkiRuntimeUnavailableError(
                    "Anki returned a mismatched terminal sync error"
                )
        else:
            raise AnkiRuntimeUnavailableError(
                "Anki returned a nonterminal sync phase as terminal"
            )
    elif (
        result is not None
        or error is not None
        or phase
        in {
            "complete",
            "failed",
            "cancelled",
        }
    ):
        raise AnkiRuntimeUnavailableError(
            "Anki returned an inconsistent nonterminal sync snapshot"
        )
    return _SyncSnapshot(
        job_id=job_id,
        operation=expected_mode,
        phase=phase,
        terminal=terminal,
        result=dict(result) if result is not None else None,
        error_code=error_code,
        error_message=error_message,
    )


def _terminal_sync_result(
    snapshot: _SyncSnapshot,
    mode: AnkiSyncMode,
) -> AnkiSyncResult:
    if snapshot.phase == "complete" and snapshot.result is not None:
        return AnkiSyncResult(snapshot.job_id, mode, snapshot.result)
    if snapshot.error_code is None or snapshot.error_message is None:
        raise AnkiRuntimeUnavailableError(
            "Anki returned an invalid terminal sync state"
        )
    raise AnkiSyncError(
        job_id=snapshot.job_id,
        mode=mode,
        code=snapshot.error_code,
        message=snapshot.error_message,
        retryable=snapshot.error_code
        not in {
            AnkiSyncErrorCode.FULL_SYNC_REQUIRED,
            AnkiSyncErrorCode.CANCELLED,
        },
    )
