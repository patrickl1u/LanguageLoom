"""Physical Anki account synchronization behavior."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from anki_builder_app.anki_runtime.errors import AnkiSyncError
from anki_builder_app.anki_runtime.models import AnkiSyncErrorCode
from anki_builder_app.anki_runtime.ports import AnkiGatewaySyncClient
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_targets.provisioning import StudyTargetProvisioner
from anki_builder_app.users import AnkiAccount
from anki_builder_app.users.ankiweb_identity import ACCOUNT_BINDING_VERSION_KEY

from .models import AnkiAccountSyncResult, MEDIA_SYNC_SLICE_SECONDS, SYNC_ACTION_TIMEOUT_SECONDS


class AnkiFullDownloadRefusedError(RuntimeError):
    """Refuse an automatic destructive direction for a nonempty profile."""

    code = AnkiSyncErrorCode.FULL_SYNC_REQUIRED
    retryable = False


class AnkiAccountSyncService:
    """Synchronize one loaded Anki profile and provision its study targets."""

    def __init__(self, provisioner: StudyTargetProvisioner) -> None:
        self.provisioner = provisioner

    def synchronize(
        self,
        client: AnkiGatewaySyncClient,
        account: AnkiAccount,
        profiles: list[StudyProfile],
        *,
        allow_full_download: bool,
        renew_lease: Callable[[], object],
    ) -> AnkiAccountSyncResult:
        """Run sync, target provisioning, and persisted sync-state export."""

        renew_lease()
        client.invoke("version")
        self._sync_or_download_collection(
            client,
            allow_full_download=allow_full_download and _is_initial_connection(account),
            renew_lease=renew_lease,
        )
        for profile in profiles:
            renew_lease()
            self.provisioner.ensure_ready(client, profile)
        renew_lease()
        client.sync_collection(
            include_media=False,
            timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
        )
        media_pending = self._sync_media_slice(client)
        renew_lease()
        exported_state = client.invoke("ankiBuilderExportSyncState")
        return AnkiAccountSyncResult(
            registration_payload_json=(
                _json_text(exported_state) if exported_state is not None else None
            ),
            media_pending=media_pending,
        )

    def continue_media(
        self,
        client: AnkiGatewaySyncClient,
        *,
        renew_lease: Callable[[], object],
    ) -> AnkiAccountSyncResult:
        """Run one bounded media-continuation slice for an existing account."""

        renew_lease()
        client.invoke("version")
        media_pending = self._sync_media_slice(client)
        renew_lease()
        exported_state = client.invoke("ankiBuilderExportSyncState")
        return AnkiAccountSyncResult(
            registration_payload_json=(
                _json_text(exported_state) if exported_state is not None else None
            ),
            media_pending=media_pending,
        )

    def _sync_or_download_collection(
        self,
        client: AnkiGatewaySyncClient,
        *,
        allow_full_download: bool,
        renew_lease: Callable[[], object],
    ) -> None:
        try:
            renew_lease()
            client.sync_collection(
                include_media=False,
                timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
            )
            return
        except AnkiSyncError as exc:
            if exc.code is not AnkiSyncErrorCode.FULL_SYNC_REQUIRED:
                raise
            if not allow_full_download:
                raise
            note_count = self._collection_note_count(client)
            if note_count:
                raise AnkiFullDownloadRefusedError(
                    "refusing destructive Anki full download because the local "
                    f"user profile already has {note_count} note(s)"
                ) from exc
        renew_lease()
        client.download_full_sync(
            timeout_seconds=SYNC_ACTION_TIMEOUT_SECONDS,
        )

    @staticmethod
    def _sync_media_slice(client: AnkiGatewaySyncClient) -> bool:
        try:
            client.sync_media(timeout_seconds=MEDIA_SYNC_SLICE_SECONDS)
        except AnkiSyncError as exc:
            if exc.code in {
                AnkiSyncErrorCode.CANCELLED,
                AnkiSyncErrorCode.DEADLINE_EXCEEDED,
            } and not exc.runtime_quarantined:
                return True
            raise
        return False

    @staticmethod
    def _collection_note_count(client: AnkiGatewaySyncClient) -> int:
        note_ids = client.invoke("findNotes", {"query": ""}) or []
        return len(note_ids)


def _is_initial_connection(account: AnkiAccount) -> bool:
    """Only an unpublished, isolated setup profile may bootstrap by download.

    An established collection with zero notes may contain local deletions. It
    must not be replaced just because a note-count check would report empty.
    """
    payload = account.registration_payload
    return (
        account.registration_status == "syncing"
        and isinstance(payload, dict)
        and payload.get(ACCOUNT_BINDING_VERSION_KEY) == 1
        and re.fullmatch(
            rf"AnkiBuilderAccount-{account.app_user_id}-[0-9a-f]{{32}}",
            account.anki_profile_name,
        ) is not None
    )


def _json_text(value: object) -> str:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value
        return json.dumps(parsed, sort_keys=True)
    return json.dumps(value, sort_keys=True)
