"""Application-facing protocols implemented by gateway-owned sessions."""

from __future__ import annotations

from typing import Protocol

from anki_builder_app.libs.anki_connect.factory import AnkiClientProtocol

from .models import AnkiRecoveryDestinationAuthorization, AnkiSyncResult


class AnkiRecoveryDestinationAuthorizationRepository(Protocol):
    """Read the active durable authority for a recovery destination."""

    def active_destination_authorization(
        self,
        app_user_id: int,
    ) -> AnkiRecoveryDestinationAuthorization | None: ...


class AnkiGatewaySyncClient(AnkiClientProtocol, Protocol):
    """Anki client whose synchronization lifecycle is gateway-owned."""

    def reset_registration(self) -> object: ...

    def sync_media(self, *, timeout_seconds: float) -> object: ...

    def sync_collection(
        self,
        *,
        include_media: bool,
        timeout_seconds: float,
    ) -> object: ...

    def download_full_sync(self, *, timeout_seconds: float) -> object: ...

    def download_recovery_collection(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult: ...

    def reset_recovery_media(self) -> object: ...

    def download_recovery_media(
        self,
        *,
        timeout_seconds: float,
    ) -> AnkiSyncResult: ...
