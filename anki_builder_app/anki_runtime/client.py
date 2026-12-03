"""HTTP client for one gateway-owned Anki runtime session."""

from __future__ import annotations

import math
import secrets
import hashlib
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from anki_builder_app.external.calls import ExternalCallError, ExternalCallFailureKind
from anki_builder_app.external.http import ExternalHttpClient, ExternalHttpRequest
from anki_builder_app.libs.anki_connect.client import (
    AnkiConnectClient,
    AnkiConnectError,
    AnkiConnectSettings,
)

from .admission import AnkiAdmissionWaitBudget
from .errors import AnkiAdmissionTimeoutError, AnkiBusyError, AnkiRuntimeUnavailableError, AnkiSyncError
from .models import (
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiSyncErrorCode,
    AnkiSyncMode,
    AnkiSyncResult,
    validate_gateway_anki_action,
)
from .ports import AnkiGatewaySyncClient

GATEWAY_PROVIDER_ID = "anki_runtime_gateway"
GATEWAY_SYNC_ACTION = "sync"
GATEWAY_SYNC_TIMEOUT_SECONDS = 600.0
GATEWAY_SYNC_ABORT_GRACE_SECONDS = 35.0
MAX_ADMISSION_ATTEMPT_SECONDS = 30.0
logger = logging.getLogger(__name__)


class AnkiGatewaySessionClient(AnkiConnectClient):
    """Anki facade whose raw calls are fenced by one gateway session."""

    def __init__(
        self,
        *,
        gateway_url: str,
        session_id: str,
        http_client: ExternalHttpClient,
        timeout_seconds: float,
        access_mode: AnkiOperationAccessMode = AnkiOperationAccessMode.NORMAL,
    ) -> None:
        if not isinstance(access_mode, AnkiOperationAccessMode):
            raise TypeError("access_mode must be an AnkiOperationAccessMode")
        super().__init__(
            AnkiConnectSettings(gateway_url.rstrip("/"), timeout_seconds),
            http_client,
        )
        self._gateway_url = gateway_url.rstrip("/")
        self._session_id = session_id
        self._access_mode = access_mode

    def invoke(
        self,
        action: str,
        params: Mapping[str, object] | None = None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        """Invoke AnkiConnect through the active, gateway-validated session."""

        cleaned_action = validate_gateway_anki_action(
            action,
            params,
            access_mode=self._access_mode,
        )
        return self._invoke_cleaned(
            cleaned_action,
            params,
            timeout_seconds=timeout_seconds,
            deadline_monotonic=deadline_monotonic,
        )

    def _invoke_cleaned(
        self,
        action: str,
        params: Mapping[str, object] | None,
        *,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> Any:
        """Send one already-validated gateway control action."""

        effective_timeout_seconds = (
            self.settings.timeout_seconds
            if timeout_seconds is None
            else timeout_seconds
        )
        response = self.http_client.execute(
            ExternalHttpRequest(
                provider_id=GATEWAY_PROVIDER_ID,
                operation=action,
                method="POST",
                url=f"{self._gateway_url}/v1/sessions/{self._session_id}/invoke",
                timeout_seconds=effective_timeout_seconds,
                deadline_monotonic=deadline_monotonic,
                accepted_statuses=frozenset({200}),
                json_body={
                    "action": action,
                    "params": dict(params or {}),
                    "timeout_seconds": effective_timeout_seconds,
                },
                headers={"Content-Type": "application/json"},
            )
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway returned an invalid response"
            ) from exc
        if (
            not isinstance(payload, dict)
            or "result" not in payload
            or "error" not in payload
        ):
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway returned an invalid response"
            )
        error = payload["error"]
        if error is not None:
            raise _gateway_anki_connect_error(action, error)
        return payload["result"]

    def sync(
        self,
        mode: AnkiSyncMode,
        *,
        reset_local_media: bool | None = None,
        timeout_seconds: float = GATEWAY_SYNC_TIMEOUT_SECONDS,
    ) -> AnkiSyncResult:
        """Run one gateway-orchestrated sync through its terminal job state."""

        if not isinstance(mode, AnkiSyncMode):
            raise TypeError("sync mode must be an AnkiSyncMode")
        if self._access_mode is AnkiOperationAccessMode.READ_ONLY:
            raise ValueError("read-only Anki sessions cannot synchronize")
        if mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
            if reset_local_media is not False:
                raise ValueError(
                    "server-download media sync requires reset_local_media=false"
                )
        elif reset_local_media is not None:
            raise ValueError(
                "local media reset is only valid for server-download media sync"
            )
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("sync timeout must be positive and finite")
        request_body: dict[str, object] = {
            "mode": mode.value,
            "timeout_seconds": timeout_seconds,
        }
        if reset_local_media is not None:
            request_body["reset_local_media"] = reset_local_media
        try:
            response = self.http_client.execute(
                ExternalHttpRequest(
                    provider_id=GATEWAY_PROVIDER_ID,
                    operation=GATEWAY_SYNC_ACTION,
                    method="POST",
                    url=(f"{self._gateway_url}/v1/sessions/{self._session_id}/sync"),
                    timeout_seconds=(
                        timeout_seconds + GATEWAY_SYNC_ABORT_GRACE_SECONDS
                    ),
                    accepted_statuses=frozenset({200}),
                    json_body=request_body,
                    headers={"Content-Type": "application/json"},
                )
            )
        except ExternalCallError as exc:
            raise AnkiRuntimeUnavailableError(
                "The Anki runtime gateway could not complete synchronization."
            ) from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway returned an invalid sync response"
            ) from exc
        return _gateway_sync_result(payload, requested_mode=mode)

    def sync_full(self) -> None:
        """Run the collection-only post-write sync contract."""

        self.sync(AnkiSyncMode.COLLECTION)

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> None:
        """Synchronize collection state with optional bounded media completion."""

        self.sync(
            (
                AnkiSyncMode.COLLECTION_AND_MEDIA
                if include_media
                else AnkiSyncMode.COLLECTION
            ),
            timeout_seconds=timeout_seconds,
        )

    def reset_registration(self) -> object:
        """Reset the loaded collection through the gateway's destructive fence."""

        return self.invoke("ankiBuilderResetRegistration")

    def sync_media(self, *, timeout_seconds: float) -> None:
        """Upload and download media without repeating collection synchronization."""

        self.sync(AnkiSyncMode.MEDIA, timeout_seconds=timeout_seconds)

    def download_full_sync(
        self,
        *,
        timeout_seconds: float,
    ) -> None:
        """Replace the local collection from authoritative AnkiWeb state."""

        self.sync(
            AnkiSyncMode.FULL_DOWNLOAD,
            timeout_seconds=timeout_seconds,
        )

    def download_recovery_collection(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        """Replace a recovery destination without ordinary collection sync."""

        return self.sync(
            AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
            timeout_seconds=timeout_seconds,
        )

    def download_recovery_media(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult:
        """Resume destination media after the durable reset transition."""

        return self.sync(
            AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
            reset_local_media=False,
            timeout_seconds=timeout_seconds,
        )

    def reset_recovery_media(self) -> object:
        """Reset destination media locally before its durable phase transition."""

        return self._invoke_cleaned(
            "ankiBuilderServerDownloadMediaReset",
            None,
        )


class AnkiGatewayClientFactory:
    """Open and close profile-fenced sessions through the internal gateway."""

    def __init__(
        self,
        *,
        gateway_url: str,
        http_client: ExternalHttpClient,
        timeout_seconds: float,
        queue_timeout_seconds: float,
        dry_run: bool,
    ) -> None:
        self.gateway_url = gateway_url.rstrip("/")
        self.http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.queue_timeout_seconds = queue_timeout_seconds
        self.dry_run = dry_run

    @contextmanager
    def open_session(
        self,
        context: AnkiOperationContext,
        *,
        admission: AnkiAdmissionWaitBudget | None = None,
    ) -> Iterator[AnkiGatewaySyncClient]:
        """Yield one client that remains bound to the acquired runtime lane."""

        if self.dry_run:
            from anki_builder_app.libs.anki_connect.fake_client import (
                FakeAnkiConnectClient,
            )

            yield FakeAnkiConnectClient(url=f"fake://{context.runtime_id}")
            return

        session_id = self._open(context, admission=admission)
        try:
            client = AnkiGatewaySessionClient(
                gateway_url=self.gateway_url,
                session_id=session_id,
                http_client=self.http_client,
                timeout_seconds=self.timeout_seconds,
                access_mode=context.access_mode,
            )
            yield client
        finally:
            self._close(session_id)

    def _open(
        self, context: AnkiOperationContext, *, admission: AnkiAdmissionWaitBudget | None
    ) -> str:
        if (
            admission is None
            or not admission.retry_enabled
            or context.priority is not AnkiOperationPriority.INTERACTIVE
        ):
            return self._open_once(context, queue_timeout_seconds=self.queue_timeout_seconds)

        correlation = "sha256:" + hashlib.sha256(context.operation_id.encode()).hexdigest()
        session_id: str | None = None
        try:
            with admission.waiting() as wait:
                while True:
                    queue_seconds = min(
                        MAX_ADMISSION_ATTEMPT_SECONDS,
                        self.queue_timeout_seconds,
                        wait.remaining_seconds(),
                    )
                    try:
                        session_id = self._open_once(
                            context,
                            queue_timeout_seconds=queue_seconds,
                            deadline_monotonic=wait.request_deadline(queue_seconds, self.timeout_seconds),
                        )
                    except AnkiBusyError:
                        logger.info(
                            "Anki admission waiting operation=%s runtime=%s",
                            correlation, context.runtime_id,
                        )
                        wait.retry()
                        continue
                    wait.acquired()
                    return session_id
        except BaseException as exc:
            if session_id is not None:
                self._close(session_id)
            if isinstance(exc, AnkiAdmissionTimeoutError):
                logger.warning(
                    "Anki admission exhausted operation=%s runtime=%s",
                    correlation, context.runtime_id,
                )
            raise

    def _open_once(
        self,
        context: AnkiOperationContext,
        *,
        queue_timeout_seconds: float,
        deadline_monotonic: float | None = None,
    ) -> str:
        try:
            response = self.http_client.execute(
                ExternalHttpRequest(
                    provider_id=GATEWAY_PROVIDER_ID,
                    operation="open_session",
                    method="POST",
                    url=f"{self.gateway_url}/v1/sessions",
                    timeout_seconds=queue_timeout_seconds + self.timeout_seconds,
                    deadline_monotonic=deadline_monotonic,
                    accepted_statuses=frozenset({201}),
                    json_body={
                        "operation_id": context.operation_id,
                        "operation_name": context.operation_name,
                        "runtime_id": context.runtime_id,
                        "profile_name": context.profile_name,
                        "account_id": context.account_id,
                        "app_user_id": context.app_user_id,
                        "actor_user_id": context.actor_user_id,
                        "profile_id": context.profile_id,
                        "priority": int(context.priority),
                        "profile_load_mode": context.profile_load_mode.value,
                        "access_mode": context.access_mode.value,
                        "maintenance_owner": context.maintenance_owner,
                        "profile_sync_state": context.profile_sync_state,
                        "unload_on_close": context.unload_on_close,
                        "queue_timeout_seconds": queue_timeout_seconds,
                    },
                    headers={"Content-Type": "application/json"},
                )
            )
        except ExternalCallError as exc:
            if exc.status_code == 429:
                raise AnkiBusyError(
                    "Anki is currently handling another operation; waiting for access."
                ) from exc
            logger.warning(
                "Anki admission unavailable operation=sha256:%s runtime=%s status=%s failure_type=%s",
                hashlib.sha256(context.operation_id.encode()).hexdigest(),
                context.runtime_id, exc.status_code, type(exc).__name__,
            )
            raise AnkiRuntimeUnavailableError(
                "The Anki runtime gateway is unavailable."
            ) from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway did not return a valid session."
            ) from exc
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway did not return a session."
            )
        return session_id

    def _close(self, session_id: str) -> None:
        try:
            self.http_client.execute(
                ExternalHttpRequest(
                    provider_id=GATEWAY_PROVIDER_ID,
                    operation="close_session",
                    method="DELETE",
                    url=f"{self.gateway_url}/v1/sessions/{session_id}",
                    timeout_seconds=self.timeout_seconds,
                    accepted_statuses=frozenset({202, 204, 404}),
                )
            )
        except ExternalCallError as exc:
            # The gateway expires abandoned sessions. Do not mask workflow errors.
            logger.warning(
                "Anki session close unconfirmed type=%s status=%s",
                type(exc).__name__, exc.status_code,
            )
            return


def new_operation_id() -> str:
    """Return an opaque operation id for non-Discord entry points."""

    return secrets.token_urlsafe(18)


def _gateway_anki_connect_error(
    requested_action: str,
    payload: object,
) -> AnkiConnectError:
    if not isinstance(payload, dict):
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid error response"
        )
    action = payload.get("action")
    kind_value = payload.get("kind")
    message = payload.get("message")
    retryable = payload.get("retryable")
    status_code = payload.get("status_code")
    if (
        action != requested_action
        or not isinstance(kind_value, str)
        or not isinstance(message, str)
        or not message.strip()
        or not isinstance(retryable, bool)
        or (
            status_code is not None
            and (
                not isinstance(status_code, int)
                or isinstance(status_code, bool)
                or status_code < 100
                or status_code > 599
            )
        )
    ):
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid error response"
        )
    try:
        kind = ExternalCallFailureKind(kind_value)
    except ValueError as exc:
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid error response"
        ) from exc
    return AnkiConnectError(
        action=action,
        kind=kind,
        message=message,
        retryable=retryable,
        status_code=status_code,
    )


def _gateway_sync_result(
    payload: object,
    *,
    requested_mode: AnkiSyncMode,
) -> AnkiSyncResult:
    if not isinstance(payload, dict):
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid sync response"
        )
    job_id = payload.get("job_id")
    raw_mode = payload.get("mode")
    result = payload.get("result")
    error = payload.get("error")
    if not isinstance(job_id, str) or not job_id or raw_mode != requested_mode.value:
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid sync response"
        )
    if error is None:
        if not isinstance(result, dict):
            raise AnkiRuntimeUnavailableError(
                "Anki runtime gateway returned an invalid sync response"
            )
        return AnkiSyncResult(job_id, requested_mode, result)
    if result is not None or not isinstance(error, dict):
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid sync response"
        )
    raw_code = error.get("code")
    message = error.get("message")
    retryable = error.get("retryable")
    runtime_quarantined = error.get("runtime_quarantined")
    if (
        not isinstance(raw_code, str)
        or not isinstance(message, str)
        or not message.strip()
        or not isinstance(retryable, bool)
        or not isinstance(runtime_quarantined, bool)
    ):
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid sync error"
        )
    try:
        code = AnkiSyncErrorCode(raw_code)
    except ValueError as exc:
        raise AnkiRuntimeUnavailableError(
            "Anki runtime gateway returned an invalid sync error"
        ) from exc
    raise AnkiSyncError(
        job_id=job_id,
        mode=requested_mode,
        code=code,
        message=message,
        retryable=retryable,
        runtime_quarantined=runtime_quarantined,
    )
