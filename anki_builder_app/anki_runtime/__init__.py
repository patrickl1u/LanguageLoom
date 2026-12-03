"""Serialized multi-user access to headless Anki runtimes."""

from .client import AnkiGatewayClientFactory, AnkiGatewaySessionClient
from .errors import (
    AnkiBusyError,
    AnkiConflictError,
    AnkiRuntimeUnavailableError,
    AnkiSyncError,
)
from .models import (
    ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
    ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
    ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME,
    ANKI_USER_SYNC_MEDIA_OPERATION_NAME,
    ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncErrorCode,
    AnkiSyncMode,
    AnkiSyncResult,
    registration_runtime_id,
)

__all__ = [
    "ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME",
    "ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME",
    "ANKI_USER_SYNC_ACCOUNT_OPERATION_NAME",
    "ANKI_USER_SYNC_MEDIA_OPERATION_NAME",
    "ANKI_USER_SYNC_MUTATION_RECOVERY_OPERATION_NAME",
    "AnkiBusyError",
    "AnkiConflictError",
    "AnkiGatewayClientFactory",
    "AnkiGatewaySessionClient",
    "AnkiOperationAccessMode",
    "AnkiOperationContext",
    "AnkiOperationPriority",
    "AnkiProfileLoadMode",
    "AnkiRuntimeUnavailableError",
    "AnkiSyncError",
    "AnkiSyncErrorCode",
    "AnkiSyncMode",
    "AnkiSyncResult",
    "registration_runtime_id",
]
