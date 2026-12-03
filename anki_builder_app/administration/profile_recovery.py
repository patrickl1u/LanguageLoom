"""Guarded migration of one Anki profile to a dedicated destination runtime."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from anki_builder_app.administration.study_target_clone_data import (
    extract_local_media_references,
)
from anki_builder_app.administration.profile_recovery_snapshot import (
    ProfileRecoverySnapshotReader,
)
from anki_builder_app.anki_runtime import (
    ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
    ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME,
    AnkiGatewayClientFactory,
    AnkiOperationAccessMode,
    AnkiOperationContext,
    AnkiOperationPriority,
    AnkiProfileLoadMode,
    AnkiSyncMode,
    AnkiSyncResult,
)
from anki_builder_app.anki_runtime.client import new_operation_id
from anki_builder_app.anki_runtime.models import (
    valid_server_download_collection_sync_output,
    valid_server_download_media_sync_output,
)
from anki_builder_app.anki_runtime.ports import AnkiGatewaySyncClient
from anki_builder_app.observability.audit import AuditContext, AuditEventSink
from anki_builder_app.persistence.unit_of_work import (
    CanonicalUnitOfWork,
    CanonicalUnitOfWorkFactory,
)
from anki_builder_app.study_profiles.models import StudyProfile
from anki_builder_app.study_profiles.ports import StudyProfileRepository
from anki_builder_app.study_targets.models import StudyTarget
from anki_builder_app.user_sync.models import (
    SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
    AnkiUserSyncFailure,
    AnkiUserSyncLeaseLostError,
    AnkiUserSyncQueueJob,
    AnkiUserSyncWorkKind,
    ServerDownloadRecoveryPhase,
    ServerDownloadRecoveryRecord,
    ordered_identifier_set_sha256,
)
from anki_builder_app.users import DISCORD_IDENTITY_PROVIDER, AnkiAccount
from anki_builder_app.users.ports import AnkiAccountRepository, UserIdentityRepository

from .errors import (
    AdministrationBusyError,
    AdministrationConflictError,
    AdministrationNotFoundError,
    AdministrationValidationError,
)


_PROFILE_RECOVERY_MAINTENANCE_PREFIX = "maintenance:profile_recovery:"
_COLLECTION_AUDIT_BATCH_SIZE = 100
_MEDIA_AUDIT_BATCH_SIZE = 100
_MAX_MEDIA_FILE_BYTES = 64 * 1024 * 1024
_MAX_MEDIA_FILE_BASE64_CHARACTERS = ((_MAX_MEDIA_FILE_BYTES + 2) // 3) * 4
_KUBERNETES_NAME = re.compile(r"(?=.{1,253}\Z)[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?")


@dataclass(frozen=True, slots=True)
class ProfileRecoveryRequest:
    """Exact operator assertions for one source-preserving migration."""

    discord_user_id: int
    expected_profile_name: str
    expected_target_id: str
    expected_deck_name: str
    expected_local_note_count: int
    minimum_authoritative_card_count: int
    destination_runtime_id: str
    destination_pvc_name: str
    source_inventory_sha256: str = ""
    authorization_sha256: str = ""
    confirmation: str = ""

    @property
    def required_confirmation(self) -> str:
        return f"DISCARD-AND-DOWNLOAD-{self.discord_user_id}"


@dataclass(frozen=True, slots=True)
class ProfileRecoveryInspection:
    """Sanitized canonical and collection inventory for authorization."""

    app_user_id: int
    account_id: str
    runtime_id: str
    profile_name: str
    target_id: str
    deck_name: str
    model_name: str
    local_note_count: int
    local_card_count: int
    target_card_count: int
    target_deck_present: bool
    target_model_present: bool
    inventory_sha256: str
    authorization_sha256: str
    destination_runtime_id: str
    destination_pvc_name: str


@dataclass(frozen=True, slots=True)
class ProfileRecoverySourceInventory:
    """Trusted, content-free identity and digest collected from the source."""

    discord_user_id: int
    app_user_id: int
    account_id: str
    runtime_id: str
    profile_name: str
    target_id: str
    deck_name: str
    model_name: str
    local_note_count: int
    inventory_sha256: str


@dataclass(frozen=True, slots=True)
class ProfileRecoverySourceRevalidation:
    """Snapshot proof plus any exact already-authorized recovery replay."""

    inspection: ProfileRecoveryInspection
    recovery_job_id: str = ""
    recovery_phase: str = ""


@dataclass(frozen=True, slots=True)
class ProfileRecoveryResult:
    """Sanitized migration receipt auditing media referenced by collection notes."""

    inspection: ProfileRecoveryInspection
    recovery_job_id: str
    phase: ServerDownloadRecoveryPhase
    downloaded: bool
    media_complete: bool
    media_inventory_sha256: str
    referenced_media_count: int
    retrievable_media_count: int
    discarded_mutation_count: int
    discarded_mutation_ids_sha256: str
    discarded_auto_split_mutation_count: int
    discarded_auto_split_mutation_ids_sha256: str
    superseded_sync_job_count: int

    def marker_payload(self) -> dict[str, object]:
        """Return the content-free marker accepted by the destination runtime."""

        return {
            "authorization_sha256": self.inspection.authorization_sha256,
            "collection_inventory_sha256": self.inspection.inventory_sha256,
            "destination_pvc_name": self.inspection.destination_pvc_name,
            "destination_runtime_id": self.inspection.destination_runtime_id,
            "media_inventory_sha256": self.media_inventory_sha256,
            "phase": self.phase.value,
            "recovery_job_id": self.recovery_job_id,
            "referenced_media_count": self.referenced_media_count,
            "retrievable_media_count": self.retrievable_media_count,
            "schema_version": 2,
        }


@dataclass(frozen=True, slots=True)
class _MediaAudit:
    """Content-free digest of files referenced by current collection notes."""

    inventory_sha256: str
    referenced_count: int
    retrievable_count: int


@dataclass(frozen=True, slots=True)
class _CollectionContentAudit:
    """Stable content/state boundaries included in a collection checkpoint."""

    note_content_sha256: str
    card_state_sha256: str
    model_definitions_sha256: str
    deck_definitions_sha256: str


class ProfileRecoveryService:
    """Authorize and execute a resumable destination-profile migration."""

    def __init__(
        self,
        *,
        destination_runtime_id: str,
        identities: UserIdentityRepository,
        accounts: AnkiAccountRepository,
        profiles: StudyProfileRepository,
        unit_of_work: CanonicalUnitOfWorkFactory,
        gateway: AnkiGatewayClientFactory,
        snapshot_reader: ProfileRecoverySnapshotReader,
        audit: AuditEventSink,
    ) -> None:
        self.destination_runtime_id = destination_runtime_id
        self.identities = identities
        self.accounts = accounts
        self.profiles = profiles
        self.unit_of_work = unit_of_work
        self.gateway = gateway
        self.snapshot_reader = snapshot_reader
        self.audit = audit

    def inspect(
        self,
        request: ProfileRecoveryRequest,
        *,
        snapshot_path: Path,
    ) -> ProfileRecoveryInspection:
        """Discover source inventory from a stable read-only collection copy."""

        self._validate_request(
            request,
            require_authorization=False,
            allow_unknown_local_note_count=True,
        )
        account, profile, app_user_id, _sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"registered"}),
        )
        return self._inspect_snapshot(
            request,
            snapshot_path=snapshot_path,
            account=account,
            profile=profile,
            app_user_id=app_user_id,
            operation_id=new_operation_id(),
            audit_event="administration.profile_recovery.discovered",
        )

    def revalidate_source_snapshot(
        self,
        request: ProfileRecoveryRequest,
        *,
        snapshot_path: Path,
        recovery_job_id: str,
    ) -> ProfileRecoveryInspection:
        """Revalidate a suspended source against one fenced durable recovery."""

        self._validate_request(request, require_authorization=True)
        if request.confirmation != request.required_confirmation:
            raise AdministrationValidationError(
                "profile recovery confirmation does not match"
            )
        job_id = recovery_job_id.strip()
        if not job_id or job_id != recovery_job_id:
            raise AdministrationValidationError("recovery job id is required")
        account, profile, app_user_id, _sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"maintenance"}),
        )
        with self.unit_of_work.open() as users:
            recovery = users.server_download_recoveries.recovery_for_job(
                job_id,
                app_user_id=app_user_id,
            )
            if recovery is None:
                raise AdministrationConflictError(
                    "requested recovery job does not exist for this user"
                )
            current = self._validate_fenced_recovery(users, recovery, profile)
            if (
                current.sync_job_id != job_id
                or current.discord_user_id != request.discord_user_id
                or current.account_id != account.account_id
                or current.source_runtime_id != account.anki_runtime_id
                or current.profile_name != account.anki_profile_name
                or current.target_id != profile.profile_id
                or current.deck_name != profile.deck_name
                or current.model_name != profile.model_name
                or current.expected_local_note_count
                != request.expected_local_note_count
                or current.minimum_authoritative_card_count
                != request.minimum_authoritative_card_count
                or current.destination_runtime_id != request.destination_runtime_id
                or current.destination_pvc_name != request.destination_pvc_name
                or current.source_inventory_sha256 != request.source_inventory_sha256
                or current.authorization_sha256 != request.authorization_sha256
            ):
                raise AdministrationConflictError(
                    "durable recovery authority changed before source revalidation"
                )

        inspection = self._inspect_snapshot(
            request,
            snapshot_path=snapshot_path,
            account=account,
            profile=profile,
            app_user_id=app_user_id,
            operation_id=current.operation_id,
            audit_event="administration.profile_recovery.source_revalidated",
        )
        if (
            inspection.inventory_sha256 != current.source_inventory_sha256
            or inspection.authorization_sha256 != current.authorization_sha256
        ):
            raise AdministrationConflictError(
                "suspended source snapshot does not match durable recovery authority"
            )
        return inspection

    def classify_source_snapshot_revalidation(
        self,
        request: ProfileRecoveryRequest,
        *,
        recovery_job_id: str,
    ) -> ServerDownloadRecoveryRecord:
        """Classify one durable replay without mutating its canonical state."""

        self._validate_request(request, require_authorization=True)
        if request.confirmation != request.required_confirmation:
            raise AdministrationValidationError(
                "profile recovery confirmation does not match"
            )
        job_id = recovery_job_id.strip()
        if not job_id or job_id != recovery_job_id:
            raise AdministrationValidationError("recovery job id is required")
        account, profile, app_user_id, _sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"registered", "maintenance"}),
        )
        target = _target_from_profile(
            profile,
            app_user_id=app_user_id,
            account_id=account.account_id,
        )
        with self.unit_of_work.open() as users:
            recovery = users.server_download_recoveries.recovery_for_job(
                job_id,
                app_user_id=app_user_id,
            )
            if recovery is None:
                raise AdministrationConflictError(
                    "requested recovery job does not exist for this user"
                )
            self._require_matching_authorization(
                recovery,
                request=request,
                account=account,
                profile=profile,
                target_digest=_target_snapshot_sha256(target),
            )
            if recovery.phase is ServerDownloadRecoveryPhase.COMPLETED:
                active = users.server_download_recoveries.active_for_user(app_user_id)
                destination_reservation = (
                    users.server_download_recoveries.active_for_destination(
                        destination_runtime_id=recovery.destination_runtime_id,
                        destination_pvc_name=recovery.destination_pvc_name,
                    )
                )
                if (
                    account.registration_status != "registered"
                    or account.anki_runtime_id != recovery.destination_runtime_id
                    or active is not None
                    or destination_reservation is not None
                ):
                    raise AdministrationConflictError(
                        "completed recovery route is not canonical"
                    )
                return recovery
            return self._validate_fenced_recovery(users, recovery, profile)

    def _inspect_snapshot(
        self,
        request: ProfileRecoveryRequest,
        *,
        snapshot_path: Path,
        account: AnkiAccount,
        profile: StudyProfile,
        app_user_id: int,
        operation_id: str,
        audit_event: str,
    ) -> ProfileRecoveryInspection:
        """Build one content-free inspection from a copied collection."""

        target = _target_from_profile(
            profile,
            app_user_id=app_user_id,
            account_id=account.account_id,
        )
        snapshot = self.snapshot_reader.read(
            snapshot_path,
            target_deck_name=profile.deck_name,
            target_model_name=profile.model_name,
        )
        inventory_sha256 = _collection_inventory_digest(
            note_count=snapshot.note_count,
            note_ids_sha256=snapshot.note_ids_sha256,
            card_count=snapshot.card_count,
            card_ids_sha256=snapshot.card_ids_sha256,
            target_card_count=snapshot.target_card_count,
            target_card_ids_sha256=snapshot.target_card_ids_sha256,
            target_deck_present=snapshot.target_deck_present,
            target_model_present=snapshot.target_model_present,
            content_audit=_CollectionContentAudit(
                note_content_sha256=snapshot.note_content_sha256,
                card_state_sha256=snapshot.card_state_sha256,
                model_definitions_sha256=(snapshot.model_definitions_sha256),
                deck_definitions_sha256=snapshot.deck_definitions_sha256,
            ),
        )
        raw = ProfileRecoveryInspection(
            app_user_id=app_user_id,
            account_id=account.account_id,
            runtime_id=account.anki_runtime_id,
            profile_name=account.anki_profile_name,
            target_id=profile.profile_id,
            deck_name=profile.deck_name,
            model_name=profile.model_name,
            local_note_count=snapshot.note_count,
            local_card_count=snapshot.card_count,
            target_card_count=snapshot.target_card_count,
            target_deck_present=snapshot.target_deck_present,
            target_model_present=snapshot.target_model_present,
            inventory_sha256=inventory_sha256,
            authorization_sha256="",
            destination_runtime_id=request.destination_runtime_id,
            destination_pvc_name=request.destination_pvc_name,
        )
        if (
            request.expected_local_note_count >= 0
            and raw.local_note_count != request.expected_local_note_count
        ):
            raise AdministrationConflictError(
                "local note count does not match the recovery assertion"
            )
        registration_digest = _sha256_text(account.registration_payload_json)
        target_digest = _target_snapshot_sha256(target)
        authorization_sha256 = _authorization_sha256(
            request,
            app_user_id=app_user_id,
            account=account,
            source_inventory_sha256=raw.inventory_sha256,
            registration_digest=registration_digest,
            target_digest=target_digest,
        )
        inspection = replace(raw, authorization_sha256=authorization_sha256)
        self.audit.record(
            audit_event,
            context=AuditContext(
                operation_id=operation_id,
                profile_id=profile.profile_id,
                subject_user_id=request.discord_user_id,
            ),
            details={
                "authorization_sha256": authorization_sha256,
                "destination_runtime_id": request.destination_runtime_id,
                "local_card_count": inspection.local_card_count,
                "local_note_count": inspection.local_note_count,
                "source_kind": "copied_sqlite_snapshot",
                "source_inventory_sha256": inspection.inventory_sha256,
                "target_card_count": inspection.target_card_count,
            },
        )
        return inspection

    def authorize(
        self,
        request: ProfileRecoveryRequest,
        *,
        expected_recovery_job_id: str | None = None,
    ) -> ServerDownloadRecoveryRecord:
        """Fence one user and persist exact source and destination authority."""

        self._validate_request(request, require_authorization=True)
        if request.confirmation != request.required_confirmation:
            raise AdministrationValidationError(
                "profile recovery confirmation does not match"
            )
        expected_job_id = (
            expected_recovery_job_id.strip()
            if expected_recovery_job_id is not None
            else ""
        )
        if expected_recovery_job_id is not None and not expected_job_id:
            raise AdministrationValidationError("recovery job id is required")
        account, profile, app_user_id, _sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"registered", "maintenance"}),
        )
        target = _target_from_profile(
            profile,
            app_user_id=app_user_id,
            account_id=account.account_id,
        )
        target_digest = _target_snapshot_sha256(target)

        with self.unit_of_work.open() as users:
            current_account = users.accounts.account_for_user(app_user_id)
            current_target = users.targets.target_by_id(profile.profile_id)
            selected_target = users.targets.selected_target(app_user_id)
            if (
                current_account is None
                or current_account.account_id != account.account_id
            ):
                raise AdministrationConflictError(
                    "Anki account changed before recovery authorization"
                )
            if (
                current_target is None
                or not _target_matches_profile(
                    current_target,
                    profile=profile,
                    app_user_id=app_user_id,
                    account_id=account.account_id,
                )
                or selected_target is None
                or selected_target.target_id != profile.profile_id
                or _target_snapshot_sha256(current_target) != target_digest
            ):
                raise AdministrationConflictError(
                    "study target changed before recovery authorization"
                )
            destination = users.runtimes.runtime_by_id(request.destination_runtime_id)
            if destination is None or not destination.enabled:
                raise AdministrationConflictError(
                    "dedicated destination runtime is unavailable"
                )
            try:
                destination_reservation = (
                    users.server_download_recoveries.active_for_destination(
                        destination_runtime_id=request.destination_runtime_id,
                        destination_pvc_name=request.destination_pvc_name,
                    )
                )
            except AnkiUserSyncLeaseLostError as exc:
                raise AdministrationBusyError(
                    "dedicated recovery destination reservation is busy"
                ) from exc
            if (
                destination_reservation is not None
                and destination_reservation.app_user_id != app_user_id
            ):
                raise AdministrationBusyError(
                    "dedicated recovery destination is reserved by another "
                    "active recovery"
                )

            active = users.server_download_recoveries.active_for_user(app_user_id)
            if expected_job_id:
                expected = users.server_download_recoveries.recovery_for_job(
                    expected_job_id,
                    app_user_id=app_user_id,
                )
                if expected is None:
                    raise AdministrationConflictError(
                        "requested recovery job does not exist for this user"
                    )
                self._require_matching_authorization(
                    expected,
                    request=request,
                    account=current_account,
                    profile=profile,
                    target_digest=target_digest,
                )
                if expected.phase is ServerDownloadRecoveryPhase.COMPLETED:
                    if destination_reservation is not None:
                        raise AdministrationConflictError(
                            "completed recovery destination was reserved again"
                        )
                    if (
                        current_account.registration_status != "registered"
                        or current_account.anki_runtime_id
                        != expected.destination_runtime_id
                    ):
                        raise AdministrationConflictError(
                            "completed recovery account was not cut over"
                        )
                    return expected
                if (
                    current_account.anki_runtime_id != expected.source_runtime_id
                    or current_account.registration_status != "maintenance"
                    or current_account.sync_status != expected.maintenance_owner
                    or active is None
                    or active.sync_job_id != expected.sync_job_id
                    or destination_reservation is None
                    or destination_reservation.sync_job_id != expected.sync_job_id
                ):
                    raise AdministrationConflictError(
                        "requested recovery job does not own the maintenance fence"
                    )
                registration_digest = _sha256_text(
                    current_account.registration_payload_json
                )
                if registration_digest != expected.registration_state_sha256:
                    raise AdministrationConflictError(
                        "stored sync state changed after recovery authorization"
                    )
                try:
                    resumed = users.server_download_recoveries.resume(
                        expected,
                        registration_state_sha256=registration_digest,
                        target_snapshot_sha256=target_digest,
                        authorization_sha256=request.authorization_sha256,
                    )
                except AnkiUserSyncLeaseLostError as exc:
                    raise AdministrationBusyError(str(exc)) from exc
                users.audit.record(
                    "administration.profile_recovery.resumed",
                    context=_audit_context(resumed),
                    details={
                        "phase": resumed.phase.value,
                        "recovery_job_id": resumed.sync_job_id,
                    },
                )
                return resumed

            if current_account.registration_status == "maintenance":
                raise AdministrationConflictError(
                    "recovery job id is required to resume maintenance"
                )
            if current_account.registration_status != "registered":
                raise AdministrationConflictError(
                    "Anki account is not available for recovery authorization"
                )
            if current_account.anki_runtime_id == request.destination_runtime_id:
                raise AdministrationConflictError(
                    "source account already uses the recovery destination"
                )
            if any(
                candidate.account_id != current_account.account_id
                and candidate.anki_runtime_id == request.destination_runtime_id
                for candidate in users.accounts.list_accounts(registered_only=False)
            ):
                raise AdministrationConflictError(
                    "dedicated recovery destination is already assigned"
                )
            if active is not None:
                raise AdministrationConflictError(
                    "another server-download recovery is already active"
                )
            if users.sync_queue.has_active_lease(app_user_id):
                raise AdministrationBusyError(
                    "Anki synchronization is active; recovery was not authorized"
                )

            registration_digest = _sha256_text(
                current_account.registration_payload_json
            )
            authorization_sha256 = _authorization_sha256(
                request,
                app_user_id=app_user_id,
                account=current_account,
                source_inventory_sha256=request.source_inventory_sha256,
                registration_digest=registration_digest,
                target_digest=target_digest,
            )
            if authorization_sha256 != request.authorization_sha256:
                raise AdministrationConflictError(
                    "authorization digest does not match the recovery assertions"
                )

            operation_id = new_operation_id()
            maintenance_owner = _profile_recovery_maintenance_owner(operation_id)
            users.accounts.upsert_account(
                replace(
                    current_account,
                    registration_status="maintenance",
                    sync_status=maintenance_owner,
                    last_sync_error="",
                )
            )
            recovery_job = users.sync_queue.authorize_server_download_recovery(
                app_user_id=app_user_id,
                operation_id=operation_id,
                maintenance_owner=maintenance_owner,
            )
            try:
                recovery = users.server_download_recoveries.create(
                    ServerDownloadRecoveryRecord(
                        sync_job_id=recovery_job.id,
                        app_user_id=app_user_id,
                        operation_id=operation_id,
                        discord_user_id=request.discord_user_id,
                        maintenance_owner=maintenance_owner,
                        account_id=current_account.account_id,
                        source_runtime_id=current_account.anki_runtime_id,
                        destination_runtime_id=request.destination_runtime_id,
                        destination_pvc_name=request.destination_pvc_name,
                        profile_name=current_account.anki_profile_name,
                        target_id=profile.profile_id,
                        deck_name=profile.deck_name,
                        model_name=profile.model_name,
                        source_inventory_sha256=request.source_inventory_sha256,
                        registration_state_sha256=registration_digest,
                        target_snapshot_sha256=target_digest,
                        authorization_sha256=authorization_sha256,
                        expected_local_note_count=request.expected_local_note_count,
                        minimum_authoritative_card_count=(
                            request.minimum_authoritative_card_count
                        ),
                        phase=ServerDownloadRecoveryPhase.AUTHORIZED,
                    )
                )
            except AnkiUserSyncLeaseLostError as exc:
                raise AdministrationBusyError(
                    "dedicated recovery destination is reserved by another "
                    "active recovery"
                ) from exc
            users.audit.record(
                "administration.profile_recovery.authorized",
                context=_audit_context(recovery),
                details={
                    "authorization_sha256": recovery.authorization_sha256,
                    "destination_pvc_name": recovery.destination_pvc_name,
                    "destination_runtime_id": recovery.destination_runtime_id,
                    "minimum_authoritative_card_count": (
                        recovery.minimum_authoritative_card_count
                    ),
                    "recovery_job_id": recovery.sync_job_id,
                    "source_inventory_sha256": recovery.source_inventory_sha256,
                    "source_runtime_id": recovery.source_runtime_id,
                },
            )
            return recovery

    def authorize_source_inventory(
        self,
        request: ProfileRecoveryRequest,
        *,
        source: ProfileRecoverySourceInventory,
    ) -> ServerDownloadRecoveryRecord:
        """Authorize one new recovery from a separately trusted source digest.

        This boundary intentionally does not open an Anki gateway session.  It
        binds the supplied source identity to current canonical ownership and
        lets :meth:`authorize` perform the transactional fence and persistence.
        """

        self._validate_request(request, require_authorization=False)
        _validate_source_inventory(source)
        if request.confirmation != request.required_confirmation:
            raise AdministrationValidationError(
                "profile recovery confirmation does not match"
            )
        if request.authorization_sha256:
            raise AdministrationValidationError(
                "source-inventory authorization computes its own digest"
            )
        if not _is_sha256(request.source_inventory_sha256):
            raise AdministrationValidationError("source inventory digest is invalid")
        if request.source_inventory_sha256 != source.inventory_sha256:
            raise AdministrationConflictError(
                "source inventory digest does not match the trusted inventory"
            )

        authority = self._resolve_source_inventory_authority(request, source=source)
        authorization_sha256 = authority[3]
        existing = authority[4]
        authorized_request = replace(
            request,
            authorization_sha256=authorization_sha256,
        )
        return self.authorize(
            authorized_request,
            expected_recovery_job_id=(
                existing.sync_job_id if existing is not None else None
            ),
        )

    def _resolve_source_inventory_authority(
        self,
        request: ProfileRecoveryRequest,
        *,
        source: ProfileRecoverySourceInventory,
    ) -> tuple[
        AnkiAccount,
        StudyProfile,
        int,
        str,
        ServerDownloadRecoveryRecord | None,
    ]:
        """Resolve exact handoff identity and any matching fenced recovery."""

        account, profile, app_user_id, _sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"registered", "maintenance"}),
        )
        if (
            source.discord_user_id != request.discord_user_id
            or source.app_user_id != app_user_id
            or source.account_id != account.account_id
            or source.runtime_id != account.anki_runtime_id
            or source.profile_name != account.anki_profile_name
            or source.target_id != profile.profile_id
            or source.deck_name != profile.deck_name
            or source.model_name != profile.model_name
            or source.local_note_count != request.expected_local_note_count
        ):
            raise AdministrationConflictError(
                "trusted source inventory does not match the canonical account and target"
            )
        if source.runtime_id == request.destination_runtime_id:
            raise AdministrationConflictError(
                "trusted source inventory already uses the recovery destination"
            )
        target = _target_from_profile(
            profile,
            app_user_id=app_user_id,
            account_id=account.account_id,
        )
        authorization_sha256 = _authorization_sha256(
            request,
            app_user_id=app_user_id,
            account=account,
            source_inventory_sha256=source.inventory_sha256,
            registration_digest=_sha256_text(account.registration_payload_json),
            target_digest=_target_snapshot_sha256(target),
        )
        existing: ServerDownloadRecoveryRecord | None = None
        with self.unit_of_work.open() as users:
            current_account = users.accounts.account_for_user(app_user_id)
            if current_account != account:
                raise AdministrationConflictError(
                    "Anki account changed while resolving source inventory authority"
                )
            active = users.server_download_recoveries.active_for_user(app_user_id)
            if account.registration_status == "registered":
                if active is not None:
                    raise AdministrationConflictError(
                        "registered account has an ambiguous active recovery"
                    )
            elif account.registration_status == "maintenance":
                if active is None:
                    raise AdministrationConflictError(
                        "maintenance account has no active recovery authority"
                    )
                existing = self._validate_fenced_recovery(users, active, profile)
                self._require_matching_authorization(
                    existing,
                    request=replace(
                        request,
                        authorization_sha256=authorization_sha256,
                    ),
                    account=account,
                    profile=profile,
                    target_digest=_target_snapshot_sha256(target),
                )
            else:
                raise AdministrationConflictError(
                    "Anki account is not available for source inventory authority"
                )
        return account, profile, app_user_id, authorization_sha256, existing

    def revalidate_source_inventory(
        self,
        request: ProfileRecoveryRequest,
        *,
        source: ProfileRecoverySourceInventory,
        snapshot_path: Path,
    ) -> ProfileRecoverySourceRevalidation:
        """Revalidate a pre-job handoff and resolve an exact orphaned authority."""

        self._validate_request(request, require_authorization=False)
        _validate_source_inventory(source)
        if request.confirmation != request.required_confirmation:
            raise AdministrationValidationError(
                "profile recovery confirmation does not match"
            )
        if request.authorization_sha256:
            raise AdministrationValidationError(
                "source-inventory revalidation computes its own digest"
            )
        if not _is_sha256(request.source_inventory_sha256):
            raise AdministrationValidationError("source inventory digest is invalid")
        if request.source_inventory_sha256 != source.inventory_sha256:
            raise AdministrationConflictError(
                "source inventory digest does not match the trusted inventory"
            )
        (
            account,
            profile,
            app_user_id,
            authorization_sha256,
            existing,
        ) = self._resolve_source_inventory_authority(request, source=source)
        inspection = self._inspect_snapshot(
            request,
            snapshot_path=snapshot_path,
            account=account,
            profile=profile,
            app_user_id=app_user_id,
            operation_id=(
                existing.operation_id if existing is not None else new_operation_id()
            ),
            audit_event="administration.profile_recovery.source_inventory_revalidated",
        )
        if (
            inspection.inventory_sha256 != source.inventory_sha256
            or inspection.authorization_sha256 != authorization_sha256
        ):
            raise AdministrationConflictError(
                "suspended source snapshot does not match the trusted handoff"
            )
        if existing is not None:
            authorized_request = replace(
                request,
                authorization_sha256=authorization_sha256,
            )
            with self.unit_of_work.open() as users:
                current = users.server_download_recoveries.recovery_for_job(
                    existing.sync_job_id,
                    app_user_id=app_user_id,
                )
                if current is None:
                    raise AdministrationConflictError(
                        "source-inventory recovery authority disappeared"
                    )
                current = self._validate_fenced_recovery(users, current, profile)
                self._require_matching_authorization(
                    current,
                    request=authorized_request,
                    account=account,
                    profile=profile,
                    target_digest=_target_snapshot_sha256(
                        _target_from_profile(
                            profile,
                            app_user_id=app_user_id,
                            account_id=account.account_id,
                        )
                    ),
                )
            existing = current
        return ProfileRecoverySourceRevalidation(
            inspection=inspection,
            recovery_job_id=(existing.sync_job_id if existing is not None else ""),
            recovery_phase=(existing.phase.value if existing is not None else ""),
        )

    def recover(
        self,
        request: ProfileRecoveryRequest,
        *,
        recovery_job_id: str,
    ) -> ProfileRecoveryResult:
        """Resume and process only the exact authorized destination migration."""

        recovery = self.authorize(
            request,
            expected_recovery_job_id=recovery_job_id,
        )
        if recovery.phase is ServerDownloadRecoveryPhase.COMPLETED:
            self._verify_completed_destination(request, recovery)
            return self.result_for_job(
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
        with self.unit_of_work.open() as users:
            claimed = users.sync_queue.claim_server_download_recovery(
                recovery.sync_job_id,
                app_user_id=recovery.app_user_id,
            )
        if claimed is None:
            raise AdministrationBusyError(
                "the exact server-download recovery job is not claimable"
            )
        try:
            self._execute_claimed(claimed)
        except Exception as exc:
            self._fail_claimed(claimed, exc)
            raise
        return self.result_for_job(
            recovery.sync_job_id,
            app_user_id=recovery.app_user_id,
        )

    def _verify_completed_destination(
        self,
        request: ProfileRecoveryRequest,
        recovery: ServerDownloadRecoveryRecord,
    ) -> None:
        """Re-audit current destination bytes before reissuing completion evidence."""

        account, profile, app_user_id, sync_state = self._resolve(
            request,
            allowed_registration_statuses=frozenset({"registered"}),
        )
        if (
            app_user_id != recovery.app_user_id
            or account.account_id != recovery.account_id
            or account.anki_runtime_id != recovery.destination_runtime_id
            or profile.profile_id != recovery.target_id
        ):
            raise AdministrationConflictError(
                "completed recovery destination identity changed"
            )
        operation_id = new_operation_id()
        with self.gateway.open_session(
            self._operation_context(
                operation_id=operation_id,
                operation_name=(ANKI_SERVER_DOWNLOAD_RECOVERY_VERIFY_OPERATION_NAME),
                account=account,
                profile=profile,
                app_user_id=app_user_id,
                actor_user_id=None,
                sync_state=sync_state,
                access_mode=AnkiOperationAccessMode.READ_ONLY,
                runtime_id=recovery.destination_runtime_id,
                profile_load_mode=AnkiProfileLoadMode.EXISTING_ONLY,
            )
        ) as client:
            destination = self._inventory(
                client,
                account=account,
                profile=profile,
                app_user_id=app_user_id,
                authorization_sha256=recovery.authorization_sha256,
                destination_runtime_id=recovery.destination_runtime_id,
                destination_pvc_name=recovery.destination_pvc_name,
                renew_lease=lambda: None,
            )
            self._validate_collection_checkpoint(recovery, destination)
            media = _audit_referenced_media(client, renew_lease=lambda: None)
        if (
            not recovery.media_inventory_sha256
            or media.inventory_sha256 != recovery.media_inventory_sha256
            or media.referenced_count != recovery.referenced_media_count
            or media.retrievable_count != recovery.retrievable_media_count
        ):
            raise AdministrationConflictError(
                "destination media changed after recovery completion"
            )
        self.audit.record(
            "administration.profile_recovery.completion_reverified",
            context=AuditContext(
                operation_id=operation_id,
                profile_id=profile.profile_id,
                subject_user_id=request.discord_user_id,
            ),
            details={
                "collection_inventory_sha256": destination.inventory_sha256,
                "media_inventory_sha256": media.inventory_sha256,
                "recovery_job_id": recovery.sync_job_id,
            },
        )

    def _execute_claimed(
        self,
        job: AnkiUserSyncQueueJob,
    ) -> AnkiUserSyncQueueJob:
        if job.work_kind is not AnkiUserSyncWorkKind.SERVER_DOWNLOAD_RECOVERY:
            raise ValueError("server recovery executor received another work kind")
        recovery, account, profile, sync_state = self._execution_snapshot(job)

        def renew_recovery_lease() -> None:
            with self.unit_of_work.open() as users:
                self._validate_fenced_recovery(users, recovery, profile)
                users.sync_queue.renew_lease(job)

        context = self._operation_context(
            operation_id=recovery.operation_id,
            operation_name=ANKI_SERVER_DOWNLOAD_RECOVERY_OPERATION_NAME,
            account=account,
            profile=profile,
            app_user_id=recovery.app_user_id,
            actor_user_id=None,
            sync_state=sync_state,
            access_mode=AnkiOperationAccessMode.MAINTENANCE,
            maintenance_owner=recovery.maintenance_owner,
            runtime_id=recovery.destination_runtime_id,
            profile_load_mode=AnkiProfileLoadMode.CREATE_OR_LOAD,
        )
        with self.gateway.open_session(context) as client:
            destination = self._inventory(
                client,
                account=account,
                profile=profile,
                app_user_id=recovery.app_user_id,
                authorization_sha256=recovery.authorization_sha256,
                destination_runtime_id=recovery.destination_runtime_id,
                destination_pvc_name=recovery.destination_pvc_name,
                renew_lease=renew_recovery_lease,
            )
            if recovery.phase is ServerDownloadRecoveryPhase.AUTHORIZED:
                if destination.local_note_count or destination.local_card_count:
                    raise AdministrationConflictError(
                        "dedicated recovery destination is not empty"
                    )
                with self.unit_of_work.open() as users:
                    current = self._validate_fenced_recovery(users, recovery, profile)
                    users.sync_queue.renew_lease(job)
                    recovery = (
                        users.server_download_recoveries.mark_destination_prepared(
                            current,
                            lease_token=job.lease_token,
                            registration_state_sha256=(
                                recovery.registration_state_sha256
                            ),
                            target_snapshot_sha256=recovery.target_snapshot_sha256,
                        )
                    )

            if recovery.phase is ServerDownloadRecoveryPhase.DESTINATION_PREPARED:
                renew_recovery_lease()
                collection_download = client.download_recovery_collection(
                    timeout_seconds=SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS
                )
                _require_server_download_proof(
                    collection_download,
                    mode=AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION,
                )
                renew_recovery_lease()
                destination = self._inventory(
                    client,
                    account=account,
                    profile=profile,
                    app_user_id=recovery.app_user_id,
                    authorization_sha256=recovery.authorization_sha256,
                    destination_runtime_id=recovery.destination_runtime_id,
                    destination_pvc_name=recovery.destination_pvc_name,
                    renew_lease=renew_recovery_lease,
                )
                self._validate_downloaded_collection(recovery, destination)
                with self.unit_of_work.open() as users:
                    current = self._validate_fenced_recovery(users, recovery, profile)
                    users.sync_queue.renew_lease(job)
                    recovery = (
                        users.server_download_recoveries.mark_collection_downloaded(
                            current,
                            lease_token=job.lease_token,
                            registration_state_sha256=(
                                recovery.registration_state_sha256
                            ),
                            target_snapshot_sha256=recovery.target_snapshot_sha256,
                            collection_inventory_sha256=(destination.inventory_sha256),
                            collection_note_count=destination.local_note_count,
                            collection_card_count=destination.local_card_count,
                            target_card_count=destination.target_card_count,
                        )
                    )
            else:
                self._validate_collection_checkpoint(recovery, destination)

            if recovery.phase is ServerDownloadRecoveryPhase.COLLECTION_DOWNLOADED:
                renew_recovery_lease()
                _require_media_reset_proof(client.reset_recovery_media())
                renew_recovery_lease()
                with self.unit_of_work.open() as users:
                    current = self._validate_fenced_recovery(users, recovery, profile)
                    users.sync_queue.renew_lease(job)
                    recovery = users.server_download_recoveries.mark_media_pending(
                        current,
                        lease_token=job.lease_token,
                        registration_state_sha256=recovery.registration_state_sha256,
                        target_snapshot_sha256=recovery.target_snapshot_sha256,
                    )

            if recovery.phase is not ServerDownloadRecoveryPhase.MEDIA_PENDING:
                raise AdministrationConflictError(
                    "server-download recovery phase cannot continue media"
                )
            self._validate_collection_checkpoint(recovery, destination)
            renew_recovery_lease()
            media_download = client.download_recovery_media(
                timeout_seconds=SERVER_DOWNLOAD_RECOVERY_ACTION_TIMEOUT_SECONDS,
            )
            _require_server_download_proof(
                media_download,
                mode=AnkiSyncMode.SERVER_DOWNLOAD_MEDIA,
                reset_local_media=False,
            )
            renew_recovery_lease()
            after_media = self._inventory(
                client,
                account=account,
                profile=profile,
                app_user_id=recovery.app_user_id,
                authorization_sha256=recovery.authorization_sha256,
                destination_runtime_id=recovery.destination_runtime_id,
                destination_pvc_name=recovery.destination_pvc_name,
                renew_lease=renew_recovery_lease,
            )
            self._validate_collection_checkpoint(recovery, after_media)
            media_audit = _audit_referenced_media(
                client,
                renew_lease=renew_recovery_lease,
            )
            exported_state = client.invoke("ankiBuilderExportSyncState")
            registration_payload_json = _json_text(exported_state)
            try:
                replace(
                    account,
                    registration_payload_json=registration_payload_json,
                ).required_sync_state()
            except ValueError as exc:
                raise AdministrationConflictError(
                    "downloaded Anki sync state is missing or invalid"
                ) from exc

            with self.unit_of_work.open() as users:
                current = self._validate_fenced_recovery(users, recovery, profile)
                users.sync_queue.renew_lease(job)
                destination_runtime = users.runtimes.runtime_by_id(
                    recovery.destination_runtime_id
                )
                if destination_runtime is None or not destination_runtime.enabled:
                    raise AdministrationConflictError(
                        "dedicated destination runtime changed before cutover"
                    )
                if any(
                    candidate.account_id != recovery.account_id
                    and candidate.anki_runtime_id == recovery.destination_runtime_id
                    for candidate in users.accounts.list_accounts(registered_only=False)
                ):
                    raise AdministrationConflictError(
                        "dedicated recovery destination became assigned"
                    )
                superseded_sync_job_ids = (
                    users.sync_queue.supersede_pending_for_server_download_recovery(
                        job,
                        lease_token=job.lease_token,
                    )
                )
                discarded = users.mutation_outcomes.discard_for_server_recovery(
                    recovery.app_user_id,
                    superseded_sync_job_ids,
                )
                discarded_mutation_ids = tuple(
                    outcome.mutation_id for outcome in discarded
                )
                discarded_auto_split = (
                    users.auto_split_mutations.resolve_nonterminal_by_server_recovery(
                        recovery.app_user_id
                    )
                )
                discarded_auto_split_ids = tuple(
                    mutation.operation_id for mutation in discarded_auto_split
                )
                superseded_sync_job_count = len(superseded_sync_job_ids)
                result_json = _recovery_result_json(
                    recovery=recovery,
                    downloaded=after_media,
                    media_audit=media_audit,
                    discarded_mutation_ids=discarded_mutation_ids,
                    discarded_auto_split_mutation_ids=discarded_auto_split_ids,
                    superseded_sync_job_count=superseded_sync_job_count,
                )
                completed_receipt = users.server_download_recoveries.complete(
                    current,
                    lease_token=job.lease_token,
                    registration_state_sha256=recovery.registration_state_sha256,
                    target_snapshot_sha256=recovery.target_snapshot_sha256,
                    media_inventory_sha256=media_audit.inventory_sha256,
                    referenced_media_count=media_audit.referenced_count,
                    retrievable_media_count=media_audit.retrievable_count,
                    result_json=result_json,
                )
                completed_job = users.sync_queue.complete_server_download_recovery(
                    job,
                    registration_payload_json=None,
                )
                current_account = users.accounts.account_for_user(recovery.app_user_id)
                if current_account is None:
                    raise AdministrationConflictError(
                        "recovery account disappeared before cutover"
                    )
                users.accounts.upsert_account(
                    replace(
                        current_account,
                        anki_runtime_id=recovery.destination_runtime_id,
                        registration_status="registered",
                        sync_status="succeeded",
                        last_sync_error="",
                        registration_payload_json=registration_payload_json,
                    )
                )
                current_target = users.targets.target_by_id(recovery.target_id)
                if current_target is None:
                    raise AdministrationConflictError(
                        "recovery target disappeared before cutover"
                    )
                users.targets.upsert_target(current_target)
                users.audit.record(
                    "administration.profile_recovery.completed",
                    context=_audit_context(completed_receipt),
                    details={
                        "collection_inventory_sha256": (after_media.inventory_sha256),
                        "destination_pvc_name": recovery.destination_pvc_name,
                        "destination_runtime_id": recovery.destination_runtime_id,
                        "discarded_auto_split_mutation_count": len(
                            discarded_auto_split_ids
                        ),
                        "discarded_auto_split_mutation_ids_sha256": (
                            ordered_identifier_set_sha256(discarded_auto_split_ids)
                        ),
                        "discarded_mutation_count": len(discarded_mutation_ids),
                        "discarded_mutation_ids_sha256": (
                            ordered_identifier_set_sha256(discarded_mutation_ids)
                        ),
                        "media_inventory_sha256": media_audit.inventory_sha256,
                        "recovery_job_id": recovery.sync_job_id,
                        "referenced_media_count": media_audit.referenced_count,
                        "source_runtime_unreferenced": True,
                        "superseded_sync_job_count": superseded_sync_job_count,
                    },
                )
        return completed_job

    @staticmethod
    def _validate_downloaded_collection(
        recovery: ServerDownloadRecoveryRecord,
        downloaded: ProfileRecoveryInspection,
    ) -> None:
        if downloaded.target_card_count < recovery.minimum_authoritative_card_count:
            raise AdministrationConflictError(
                "downloaded target card count is below the asserted minimum"
            )
        if not downloaded.target_deck_present or not downloaded.target_model_present:
            raise AdministrationConflictError(
                "downloaded collection is missing the expected deck or model"
            )

    @classmethod
    def _validate_collection_checkpoint(
        cls,
        recovery: ServerDownloadRecoveryRecord,
        observed: ProfileRecoveryInspection,
    ) -> None:
        cls._validate_downloaded_collection(recovery, observed)
        if (
            not recovery.collection_inventory_sha256
            or observed.inventory_sha256 != recovery.collection_inventory_sha256
            or observed.local_note_count != recovery.collection_note_count
            or observed.local_card_count != recovery.collection_card_count
            or observed.target_card_count != recovery.target_card_count
        ):
            raise AdministrationConflictError(
                "destination collection changed after its download checkpoint"
            )

    def _record_failure(
        self,
        job: AnkiUserSyncQueueJob,
        error: Exception,
    ) -> None:
        error_text = f"profile recovery failed: {type(error).__name__}"
        with self.unit_of_work.open() as users:
            recovery = users.server_download_recoveries.recovery_for_job(
                job.id,
                app_user_id=job.app_user_id,
            )
            if recovery is None:
                return
            current_account = users.accounts.account_for_user(job.app_user_id)
            if (
                current_account is None
                or current_account.account_id != recovery.account_id
                or current_account.anki_runtime_id != recovery.source_runtime_id
                or current_account.anki_profile_name != recovery.profile_name
                or current_account.registration_status != "maintenance"
                or current_account.sync_status != recovery.maintenance_owner
            ):
                return
            users.accounts.upsert_account(
                replace(current_account, last_sync_error=error_text)
            )
            failure = _failure(error)
            users.server_download_recoveries.record_failure(
                recovery,
                error_code=failure.error_code,
                error_type=failure.error_type,
            )
        self.audit.record(
            "administration.profile_recovery.failed",
            context=_audit_context(recovery),
            outcome="failed",
            details={
                "failure_type": type(error).__name__,
                "maintenance_fence_retained": True,
                "phase": recovery.phase.value,
                "recovery_job_id": recovery.sync_job_id,
            },
        )

    def result_for_job(
        self,
        sync_job_id: str,
        *,
        app_user_id: int,
    ) -> ProfileRecoveryResult:
        with self.unit_of_work.open() as users:
            recovery = users.server_download_recoveries.recovery_for_job(
                sync_job_id,
                app_user_id=app_user_id,
            )
        if recovery is None:
            raise AdministrationNotFoundError("server recovery job was not found")
        if recovery.phase is not ServerDownloadRecoveryPhase.COMPLETED:
            raise AdministrationBusyError("server recovery has not completed")
        result = _parse_recovery_result(recovery.result_json)
        if recovery.schema_version == 1:
            return _legacy_result(recovery, result)
        inspection = ProfileRecoveryInspection(
            app_user_id=recovery.app_user_id,
            account_id=recovery.account_id,
            runtime_id=recovery.destination_runtime_id,
            profile_name=recovery.profile_name,
            target_id=recovery.target_id,
            deck_name=recovery.deck_name,
            model_name=recovery.model_name,
            local_note_count=int(result["collection_note_count"]),
            local_card_count=int(result["collection_card_count"]),
            target_card_count=int(result["target_card_count"]),
            target_deck_present=True,
            target_model_present=True,
            inventory_sha256=str(result["collection_inventory_sha256"]),
            authorization_sha256=recovery.authorization_sha256,
            destination_runtime_id=recovery.destination_runtime_id,
            destination_pvc_name=recovery.destination_pvc_name,
        )
        return ProfileRecoveryResult(
            inspection=inspection,
            recovery_job_id=recovery.sync_job_id,
            phase=recovery.phase,
            downloaded=True,
            media_complete=True,
            media_inventory_sha256=str(result["media_inventory_sha256"]),
            referenced_media_count=int(result["referenced_media_count"]),
            retrievable_media_count=int(result["retrievable_media_count"]),
            discarded_mutation_count=int(result["discarded_mutation_count"]),
            discarded_mutation_ids_sha256=str(result["discarded_mutation_ids_sha256"]),
            discarded_auto_split_mutation_count=int(
                result["discarded_auto_split_mutation_count"]
            ),
            discarded_auto_split_mutation_ids_sha256=str(
                result["discarded_auto_split_mutation_ids_sha256"]
            ),
            superseded_sync_job_count=int(result["superseded_sync_job_count"]),
        )

    def _execution_snapshot(
        self,
        job: AnkiUserSyncQueueJob,
    ) -> tuple[
        ServerDownloadRecoveryRecord,
        AnkiAccount,
        StudyProfile,
        dict[str, Any],
    ]:
        with self.unit_of_work.open() as users:
            recovery = users.server_download_recoveries.recovery_for_job(
                job.id,
                app_user_id=job.app_user_id,
            )
            if recovery is None:
                raise AdministrationNotFoundError(
                    "server-download recovery receipt was not found"
                )
            account = users.accounts.account_for_user(job.app_user_id)
            if account is None:
                raise AdministrationNotFoundError("recovery account was not found")
        profile = self.profiles.profile_by_id(recovery.target_id)
        if profile is None:
            raise AdministrationNotFoundError("recovery study target was not found")
        with self.unit_of_work.open() as users:
            self._validate_fenced_recovery(users, recovery, profile)
        try:
            sync_state = account.required_sync_state()
        except ValueError as exc:
            raise AdministrationConflictError(
                "stored Anki sync state is missing or invalid"
            ) from exc
        return recovery, account, profile, sync_state

    def _validate_fenced_recovery(
        self,
        users: CanonicalUnitOfWork,
        recovery: ServerDownloadRecoveryRecord,
        profile: StudyProfile,
    ) -> ServerDownloadRecoveryRecord:
        current = users.server_download_recoveries.recovery_for_job(
            recovery.sync_job_id,
            app_user_id=recovery.app_user_id,
        )
        if (
            current is None
            or current.operation_id != recovery.operation_id
            or current.phase is ServerDownloadRecoveryPhase.COMPLETED
        ):
            raise AdministrationConflictError(
                "server-download recovery authorization changed"
            )
        account = users.accounts.account_for_user(recovery.app_user_id)
        if (
            account is None
            or account.account_id != recovery.account_id
            or account.anki_runtime_id != recovery.source_runtime_id
            or account.anki_profile_name != recovery.profile_name
            or account.registration_status != "maintenance"
            or account.sync_status != recovery.maintenance_owner
            or _sha256_text(account.registration_payload_json)
            != recovery.registration_state_sha256
        ):
            raise AdministrationConflictError(
                "server-download recovery maintenance fence changed"
            )
        target = users.targets.target_by_id(recovery.target_id)
        selected = users.targets.selected_target(recovery.app_user_id)
        if (
            target is None
            or not _target_matches_profile(
                target,
                profile=profile,
                app_user_id=recovery.app_user_id,
                account_id=recovery.account_id,
            )
            or selected is None
            or selected.target_id != recovery.target_id
            or _target_snapshot_sha256(target) != recovery.target_snapshot_sha256
        ):
            raise AdministrationConflictError("server-download recovery target changed")
        destination = users.runtimes.runtime_by_id(recovery.destination_runtime_id)
        if destination is None or not destination.enabled:
            raise AdministrationConflictError(
                "server-download recovery destination changed"
            )
        try:
            destination_reservation = (
                users.server_download_recoveries.active_for_destination(
                    destination_runtime_id=recovery.destination_runtime_id,
                    destination_pvc_name=recovery.destination_pvc_name,
                )
            )
        except AnkiUserSyncLeaseLostError as exc:
            raise AdministrationConflictError(
                "server-download recovery destination reservation is ambiguous"
            ) from exc
        if (
            destination_reservation is None
            or destination_reservation.sync_job_id != current.sync_job_id
            or destination_reservation.app_user_id != current.app_user_id
            or destination_reservation.operation_id != current.operation_id
            or destination_reservation.destination_runtime_id
            != current.destination_runtime_id
            or destination_reservation.destination_pvc_name
            != current.destination_pvc_name
            or recovery.destination_runtime_id != current.destination_runtime_id
            or recovery.destination_pvc_name != current.destination_pvc_name
        ):
            raise AdministrationConflictError(
                "server-download recovery destination reservation changed"
            )
        return current

    @staticmethod
    def _require_matching_authorization(
        recovery: ServerDownloadRecoveryRecord,
        *,
        request: ProfileRecoveryRequest,
        account: AnkiAccount,
        profile: StudyProfile,
        target_digest: str,
    ) -> None:
        expected_runtime = (
            recovery.destination_runtime_id
            if recovery.phase is ServerDownloadRecoveryPhase.COMPLETED
            else recovery.source_runtime_id
        )
        if (
            recovery.schema_version != 2
            or recovery.discord_user_id != request.discord_user_id
            or recovery.account_id != account.account_id
            or account.anki_runtime_id != expected_runtime
            or recovery.profile_name != request.expected_profile_name
            or recovery.target_id != profile.profile_id
            or recovery.deck_name != request.expected_deck_name
            or recovery.model_name != profile.model_name
            or recovery.source_inventory_sha256 != request.source_inventory_sha256
            or recovery.target_snapshot_sha256 != target_digest
            or recovery.authorization_sha256 != request.authorization_sha256
            or recovery.destination_runtime_id != request.destination_runtime_id
            or recovery.destination_pvc_name != request.destination_pvc_name
            or recovery.expected_local_note_count != request.expected_local_note_count
            or recovery.minimum_authoritative_card_count
            != request.minimum_authoritative_card_count
        ):
            raise AdministrationConflictError(
                "recovery assertions do not match the durable authorization"
            )

    def _fail_claimed(self, job: AnkiUserSyncQueueJob, error: Exception) -> None:
        try:
            with self.unit_of_work.open() as users:
                users.sync_queue.fail_server_download_recovery(
                    job,
                    _failure(error),
                )
        finally:
            self._record_failure(job, error)

    def _resolve(
        self,
        request: ProfileRecoveryRequest,
        *,
        allowed_registration_statuses: frozenset[str],
    ) -> tuple[AnkiAccount, StudyProfile, int, dict[str, Any]]:
        user = self.identities.user_for_identity(
            DISCORD_IDENTITY_PROVIDER,
            str(request.discord_user_id),
        )
        if user is None:
            raise AdministrationNotFoundError("Discord user is not registered")
        account = self.accounts.account_for_user(user.id)
        if (
            account is None
            or account.registration_status not in allowed_registration_statuses
        ):
            raise AdministrationNotFoundError("registered Anki account was not found")
        if account.app_user_id != user.id:
            raise AdministrationConflictError("Anki account ownership does not match")
        if account.anki_profile_name != request.expected_profile_name:
            raise AdministrationConflictError("Anki profile name does not match")
        try:
            sync_state = account.required_sync_state()
        except ValueError as exc:
            raise AdministrationConflictError(
                "stored Anki sync state is missing or invalid"
            ) from exc
        profile = self.profiles.profile_by_id(request.expected_target_id)
        if profile is None or profile.owner_user_id != request.discord_user_id:
            raise AdministrationNotFoundError("owned study target was not found")
        selected = self.profiles.selected_profile_for_user(request.discord_user_id)
        if selected is None or selected.profile_id != profile.profile_id:
            raise AdministrationConflictError("selected study target does not match")
        if profile.deck_name != request.expected_deck_name:
            raise AdministrationConflictError("study target deck does not match")
        if profile.anki_runtime_id != account.anki_runtime_id:
            raise AdministrationConflictError("study target runtime does not match")
        return account, profile, user.id, sync_state

    @staticmethod
    def _operation_context(
        *,
        operation_id: str,
        operation_name: str,
        account: AnkiAccount,
        profile: StudyProfile,
        app_user_id: int,
        actor_user_id: int | None,
        sync_state: dict[str, Any],
        access_mode: AnkiOperationAccessMode,
        runtime_id: str,
        profile_load_mode: AnkiProfileLoadMode,
        maintenance_owner: str | None = None,
    ) -> AnkiOperationContext:
        return AnkiOperationContext(
            operation_id=operation_id,
            operation_name=operation_name,
            runtime_id=runtime_id,
            profile_name=account.anki_profile_name,
            account_id=account.account_id,
            app_user_id=app_user_id,
            actor_user_id=actor_user_id,
            profile_id=profile.profile_id,
            priority=AnkiOperationPriority.INTERACTIVE,
            profile_load_mode=profile_load_mode,
            access_mode=access_mode,
            profile_sync_state=sync_state,
            maintenance_owner=maintenance_owner,
        )

    @staticmethod
    def _inventory(
        client: AnkiGatewaySyncClient,
        *,
        account: AnkiAccount,
        profile: StudyProfile,
        app_user_id: int,
        authorization_sha256: str,
        destination_runtime_id: str,
        destination_pvc_name: str,
        renew_lease: Callable[[], None],
    ) -> ProfileRecoveryInspection:
        renew_lease()
        note_ids = _id_list(client.invoke("findNotes", {"query": ""}))
        renew_lease()
        card_ids = _id_list(client.invoke("findCards", {"query": ""}))
        renew_lease()
        target_card_ids = _id_list(
            client.invoke(
                "findCards",
                {"query": f'deck:"{_query_text(profile.deck_name)}"'},
            )
        )
        renew_lease()
        deck_names_and_ids = _deck_names_and_ids(client.invoke("deckNamesAndIds"))
        deck_names = set(deck_names_and_ids)
        renew_lease()
        model_names = _string_set(client.invoke("modelNames"))
        content_audit = _audit_collection_content(
            client,
            note_ids=note_ids,
            card_ids=card_ids,
            deck_names_and_ids=deck_names_and_ids,
            model_names=model_names,
            renew_lease=renew_lease,
        )
        inventory_sha256 = _collection_inventory_sha256(
            note_ids=note_ids,
            card_ids=card_ids,
            target_card_ids=target_card_ids,
            target_deck_present=profile.deck_name in deck_names,
            target_model_present=profile.model_name in model_names,
            content_audit=content_audit,
        )
        return ProfileRecoveryInspection(
            app_user_id=app_user_id,
            account_id=account.account_id,
            runtime_id=account.anki_runtime_id,
            profile_name=account.anki_profile_name,
            target_id=profile.profile_id,
            deck_name=profile.deck_name,
            model_name=profile.model_name,
            local_note_count=len(note_ids),
            local_card_count=len(card_ids),
            target_card_count=len(target_card_ids),
            target_deck_present=profile.deck_name in deck_names,
            target_model_present=profile.model_name in model_names,
            inventory_sha256=inventory_sha256,
            authorization_sha256=authorization_sha256,
            destination_runtime_id=destination_runtime_id,
            destination_pvc_name=destination_pvc_name,
        )

    def _validate_request(
        self,
        request: ProfileRecoveryRequest,
        *,
        require_authorization: bool,
        allow_unknown_local_note_count: bool = False,
    ) -> None:
        if request.discord_user_id <= 0:
            raise AdministrationValidationError("Discord user id must be positive")
        for value, label in (
            (request.expected_profile_name, "expected profile name"),
            (request.expected_target_id, "expected target id"),
            (request.expected_deck_name, "expected deck name"),
            (request.destination_pvc_name, "destination PVC name"),
        ):
            if not value.strip() or value != value.strip():
                raise AdministrationValidationError(f"{label} is required")
        if not self.destination_runtime_id:
            raise AdministrationValidationError(
                "profile recovery destination runtime is not configured"
            )
        if request.destination_runtime_id != self.destination_runtime_id:
            raise AdministrationValidationError(
                "request does not match the configured recovery destination runtime"
            )
        if _KUBERNETES_NAME.fullmatch(request.destination_pvc_name) is None:
            raise AdministrationValidationError("destination PVC name is invalid")
        if request.expected_local_note_count < 0 and not (
            allow_unknown_local_note_count and request.expected_local_note_count == -1
        ):
            raise AdministrationValidationError(
                "expected local note count cannot be negative"
            )
        if request.minimum_authoritative_card_count < 1:
            raise AdministrationValidationError(
                "minimum authoritative card count must be positive"
            )
        if require_authorization:
            for digest, label in (
                (request.source_inventory_sha256, "source inventory digest"),
                (request.authorization_sha256, "authorization digest"),
            ):
                if not _is_sha256(digest):
                    raise AdministrationValidationError(f"{label} is invalid")


def _validate_source_inventory(source: ProfileRecoverySourceInventory) -> None:
    if source.discord_user_id <= 0:
        raise AdministrationValidationError("source Discord user id must be positive")
    if source.app_user_id <= 0:
        raise AdministrationValidationError("source app user id must be positive")
    for value, label in (
        (source.account_id, "source account id"),
        (source.runtime_id, "source runtime id"),
        (source.profile_name, "source profile name"),
        (source.target_id, "source target id"),
        (source.deck_name, "source deck name"),
        (source.model_name, "source model name"),
    ):
        if not value.strip() or value != value.strip():
            raise AdministrationValidationError(f"{label} is required")
    if source.local_note_count < 0:
        raise AdministrationValidationError(
            "source local note count cannot be negative"
        )
    if not _is_sha256(source.inventory_sha256):
        raise AdministrationValidationError("source inventory digest is invalid")


def _profile_recovery_maintenance_owner(operation_id: str) -> str:
    cleaned_operation_id = operation_id.strip()
    if not cleaned_operation_id:
        raise ValueError("profile recovery operation id is required")
    return f"{_PROFILE_RECOVERY_MAINTENANCE_PREFIX}{cleaned_operation_id}"


def _audit_context(recovery: ServerDownloadRecoveryRecord) -> AuditContext:
    return AuditContext(
        operation_id=recovery.operation_id,
        profile_id=recovery.target_id,
        subject_user_id=recovery.discord_user_id,
    )


def _id_list(value: object) -> tuple[int, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, int) or isinstance(item, bool) or item <= 0
        for item in value
    ):
        raise RuntimeError("Anki returned an invalid identifier list")
    if len(set(value)) != len(value):
        raise RuntimeError("Anki returned a duplicate identifier list")
    return tuple(value)


def _string_set(value: object) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RuntimeError("Anki returned an invalid name list")
    return set(value)


def _query_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _json_text(value: object) -> str:
    if isinstance(value, str):
        raw_text = value
        try:
            value = json.loads(raw_text)
        except json.JSONDecodeError:
            return raw_text
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(
        character in "0123456789abcdef" for character in value
    )


def _identifier_inventory_sha256(values: tuple[int, ...]) -> str:
    return _sha256_text(json.dumps(sorted(values), separators=(",", ":")))


def _canonical_json_value(value: object, *, label: str) -> object:
    """Return one JSON-safe value while rejecting unstable Python extensions."""

    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AdministrationConflictError(
                f"Anki returned a non-finite {label} value"
            )
        return value
    if isinstance(value, list):
        return [_canonical_json_value(item, label=label) for item in value]
    if isinstance(value, Mapping):
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise AdministrationConflictError(
                    f"Anki returned an invalid {label} object key"
                )
            result[key] = _canonical_json_value(item, label=label)
        return result
    raise AdministrationConflictError(f"Anki returned an invalid {label} value")


def _canonical_sequence_sha256(
    values: Iterable[object],
    *,
    item_count: int,
    label: str,
) -> str:
    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            {
                "item_count": item_count,
                "label": label,
                "schema_version": 1,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    digest.update(b"\n")
    observed_count = 0
    for value in values:
        digest.update(
            json.dumps(
                value,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        digest.update(b"\n")
        observed_count += 1
    if observed_count != item_count:
        raise AdministrationConflictError(
            f"Anki returned an incomplete {label} inventory"
        )
    return digest.hexdigest()


def _positive_row_id(value: object, *, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise AdministrationConflictError(f"Anki returned an invalid {label}")
    return value


def _integer_row_value(value: object, *, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise AdministrationConflictError(f"Anki returned an invalid {label}")
    return value


def _required_row_text(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise AdministrationConflictError(f"Anki returned an invalid {label}")
    return value


def _rows_by_expected_id(
    value: object,
    *,
    expected_ids: tuple[int, ...],
    id_field: str,
    label: str,
) -> dict[int, Mapping[str, object]]:
    if not isinstance(value, list) or len(value) != len(expected_ids):
        raise AdministrationConflictError(f"Anki returned an invalid {label} inventory")
    rows: dict[int, Mapping[str, object]] = {}
    for raw_row in value:
        if not isinstance(raw_row, Mapping):
            raise AdministrationConflictError(f"Anki returned an invalid {label} row")
        row_id = _positive_row_id(raw_row.get(id_field), label=f"{label} id")
        if row_id in rows:
            raise AdministrationConflictError(f"Anki returned a duplicate {label} row")
        rows[row_id] = raw_row
    if set(rows) != set(expected_ids):
        raise AdministrationConflictError(f"Anki returned mismatched {label} rows")
    return rows


def _note_content_projection(row: Mapping[str, object]) -> dict[str, object]:
    note_id = _positive_row_id(row.get("noteId"), label="notesInfo note id")
    model_name = _required_row_text(
        row.get("modelName"),
        label="notesInfo model name",
    )
    raw_tags = row.get("tags")
    if not isinstance(raw_tags, list) or any(
        not isinstance(tag, str) or not tag for tag in raw_tags
    ):
        raise AdministrationConflictError("Anki returned invalid notesInfo tags")
    if len(set(raw_tags)) != len(raw_tags):
        raise AdministrationConflictError("Anki returned duplicate notesInfo tags")
    raw_fields = row.get("fields")
    if not isinstance(raw_fields, Mapping):
        raise AdministrationConflictError("Anki returned invalid notesInfo fields")
    if any(not isinstance(field_name, str) for field_name in raw_fields):
        raise AdministrationConflictError("Anki returned invalid notesInfo fields")
    fields: list[dict[str, object]] = []
    for field_name in sorted(raw_fields):
        raw_field = raw_fields[field_name]
        if (
            not isinstance(field_name, str)
            or not field_name
            or not isinstance(raw_field, Mapping)
            or not isinstance(raw_field.get("value"), str)
        ):
            raise AdministrationConflictError("Anki returned invalid notesInfo fields")
        order = _integer_row_value(
            raw_field.get("order"),
            label="notesInfo field order",
        )
        if order < 0:
            raise AdministrationConflictError(
                "Anki returned invalid notesInfo field order"
            )
        fields.append(
            {
                "name": field_name,
                "order": order,
                "value": raw_field["value"],
            }
        )
    return {
        "fields": fields,
        "model_name": model_name,
        "note_id": note_id,
        "tags": sorted(raw_tags),
    }


def _card_state_projection(row: Mapping[str, object]) -> dict[str, object]:
    projection: dict[str, object] = {
        "card_id": _positive_row_id(
            row.get("cardId"),
            label="cardsInfo card id",
        ),
        "deck_name": _required_row_text(
            row.get("deckName"),
            label="cardsInfo deck name",
        ),
        "model_name": _required_row_text(
            row.get("modelName"),
            label="cardsInfo model name",
        ),
        "note_id": _positive_row_id(
            row.get("note"),
            label="cardsInfo note id",
        ),
    }
    for field in (
        "due",
        "factor",
        "interval",
        "lapses",
        "left",
        "ord",
        "queue",
        "reps",
        "type",
    ):
        projection[field] = _integer_row_value(
            row.get(field),
            label=f"cardsInfo {field}",
        )
    for field in ("flags", "originalDue"):
        value = row.get(field)
        projection[field] = (
            None
            if value is None
            else _integer_row_value(value, label=f"cardsInfo {field}")
        )
    for field in ("data", "originalDeckName"):
        value = row.get(field)
        if value is not None and not isinstance(value, str):
            raise AdministrationConflictError(
                f"Anki returned an invalid cardsInfo {field}"
            )
        projection[field] = value
    return projection


def _deck_names_and_ids(value: object) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise AdministrationConflictError("Anki returned invalid deck names and ids")
    result: dict[str, int] = {}
    for raw_name, raw_id in value.items():
        name = _required_row_text(raw_name, label="deck name")
        deck_id = _positive_row_id(raw_id, label="deck id")
        if name in result:
            raise AdministrationConflictError("Anki returned duplicate deck names")
        result[name] = deck_id
    if len(set(result.values())) != len(result):
        raise AdministrationConflictError("Anki returned duplicate deck ids")
    return result


def _audit_collection_content(
    client: AnkiGatewaySyncClient,
    *,
    note_ids: tuple[int, ...],
    card_ids: tuple[int, ...],
    deck_names_and_ids: Mapping[str, int],
    model_names: set[str],
    renew_lease: Callable[[], None],
) -> _CollectionContentAudit:
    ordered_note_ids = tuple(sorted(note_ids))

    def note_projections() -> Iterable[dict[str, object]]:
        for start in range(
            0,
            len(ordered_note_ids),
            _COLLECTION_AUDIT_BATCH_SIZE,
        ):
            renew_lease()
            batch = ordered_note_ids[start : start + _COLLECTION_AUDIT_BATCH_SIZE]
            rows = _rows_by_expected_id(
                client.invoke("notesInfo", {"notes": list(batch)}),
                expected_ids=batch,
                id_field="noteId",
                label="note-content",
            )
            for note_id in batch:
                yield _note_content_projection(rows[note_id])

    note_content_sha256 = _canonical_sequence_sha256(
        note_projections(),
        item_count=len(ordered_note_ids),
        label="note-content",
    )

    ordered_card_ids = tuple(sorted(card_ids))

    def card_projections() -> Iterable[dict[str, object]]:
        for start in range(
            0,
            len(ordered_card_ids),
            _COLLECTION_AUDIT_BATCH_SIZE,
        ):
            renew_lease()
            batch = ordered_card_ids[start : start + _COLLECTION_AUDIT_BATCH_SIZE]
            rows = _rows_by_expected_id(
                client.invoke("cardsInfo", {"cards": list(batch)}),
                expected_ids=batch,
                id_field="cardId",
                label="card-state",
            )
            for card_id in batch:
                yield _card_state_projection(rows[card_id])

    card_state_sha256 = _canonical_sequence_sha256(
        card_projections(),
        item_count=len(ordered_card_ids),
        label="card-state",
    )

    def model_projections() -> Iterable[dict[str, object]]:
        for model_name in sorted(model_names):
            renew_lease()
            raw_fields = client.invoke(
                "modelFieldNames",
                {"modelName": model_name},
            )
            if not isinstance(raw_fields, list) or any(
                not isinstance(field_name, str) or not field_name
                for field_name in raw_fields
            ):
                raise AdministrationConflictError(
                    "Anki returned invalid model field definitions"
                )
            if len(set(raw_fields)) != len(raw_fields):
                raise AdministrationConflictError(
                    "Anki returned duplicate model field definitions"
                )
            renew_lease()
            templates = _canonical_json_value(
                client.invoke("modelTemplates", {"modelName": model_name}),
                label="model templates",
            )
            renew_lease()
            styling = _canonical_json_value(
                client.invoke("modelStyling", {"modelName": model_name}),
                label="model styling",
            )
            yield {
                "field_names": raw_fields,
                "model_name": model_name,
                "styling": styling,
                "templates": templates,
            }

    model_definitions_sha256 = _canonical_sequence_sha256(
        model_projections(),
        item_count=len(model_names),
        label="model-definitions",
    )

    def deck_projections() -> Iterable[dict[str, object]]:
        for deck_name in sorted(deck_names_and_ids):
            renew_lease()
            config = _canonical_json_value(
                client.invoke("getDeckConfig", {"deck": deck_name}),
                label="deck config",
            )
            yield {
                "config": config,
                "deck_id": deck_names_and_ids[deck_name],
                "deck_name": deck_name,
            }

    deck_definitions_sha256 = _canonical_sequence_sha256(
        deck_projections(),
        item_count=len(deck_names_and_ids),
        label="deck-definitions",
    )
    return _CollectionContentAudit(
        note_content_sha256=note_content_sha256,
        card_state_sha256=card_state_sha256,
        model_definitions_sha256=model_definitions_sha256,
        deck_definitions_sha256=deck_definitions_sha256,
    )


def _collection_inventory_sha256(
    *,
    note_ids: tuple[int, ...],
    card_ids: tuple[int, ...],
    target_card_ids: tuple[int, ...],
    target_deck_present: bool,
    target_model_present: bool,
    content_audit: _CollectionContentAudit | None = None,
) -> str:
    return _collection_inventory_digest(
        note_count=len(note_ids),
        note_ids_sha256=_identifier_inventory_sha256(note_ids),
        card_count=len(card_ids),
        card_ids_sha256=_identifier_inventory_sha256(card_ids),
        target_card_count=len(target_card_ids),
        target_card_ids_sha256=_identifier_inventory_sha256(target_card_ids),
        target_deck_present=target_deck_present,
        target_model_present=target_model_present,
        content_audit=content_audit,
    )


def _collection_inventory_digest(
    *,
    note_count: int,
    note_ids_sha256: str,
    card_count: int,
    card_ids_sha256: str,
    target_card_count: int,
    target_card_ids_sha256: str,
    target_deck_present: bool,
    target_model_present: bool,
    content_audit: _CollectionContentAudit | None = None,
) -> str:
    if (
        any(
            type(count) is not int or count < 0
            for count in (note_count, card_count, target_card_count)
        )
        or target_card_count > card_count
        or any(
            not _is_sha256(digest)
            for digest in (
                note_ids_sha256,
                card_ids_sha256,
                target_card_ids_sha256,
            )
        )
    ):
        raise ValueError("collection inventory digest inputs are invalid")
    payload = {
        "card_count": card_count,
        "card_ids_sha256": card_ids_sha256,
        "note_count": note_count,
        "note_ids_sha256": note_ids_sha256,
        "schema_version": 1 if content_audit is None else 2,
        "target_card_count": target_card_count,
        "target_card_ids_sha256": target_card_ids_sha256,
        "target_deck_present": target_deck_present,
        "target_model_present": target_model_present,
    }
    if content_audit is not None:
        payload.update(
            {
                "card_state_sha256": content_audit.card_state_sha256,
                "deck_definitions_sha256": (content_audit.deck_definitions_sha256),
                "model_definitions_sha256": (content_audit.model_definitions_sha256),
                "note_content_sha256": content_audit.note_content_sha256,
            }
        )
    return _sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _target_snapshot_sha256(target: StudyTarget) -> str:
    payload = {
        "anki_account_id": target.anki_account_id,
        "app_user_id": target.app_user_id,
        "card_template_id": target.card_template_id,
        "channel_id": target.channel_id,
        "deck_name": target.deck_name,
        "default_for_language": target.default_for_language,
        "display_name": target.display_name,
        "enabled": target.enabled,
        "guild_id": target.guild_id,
        "language_pack_id": target.language_pack_id,
        "lookup_deck_name": target.lookup_deck_name,
        "model_name": target.model_name,
        "source_language": target.source_language,
        "target_id": target.target_id,
        "target_language": target.target_language,
    }
    return _sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _authorization_sha256(
    request: ProfileRecoveryRequest,
    *,
    app_user_id: int,
    account: AnkiAccount,
    source_inventory_sha256: str,
    registration_digest: str,
    target_digest: str,
) -> str:
    if not _is_sha256(source_inventory_sha256):
        raise AdministrationValidationError("source inventory digest is invalid")
    payload = {
        "account_id": account.account_id,
        "app_user_id": app_user_id,
        "deck_name": request.expected_deck_name,
        "destination_pvc_name": request.destination_pvc_name,
        "destination_runtime_id": request.destination_runtime_id,
        "discord_user_id": request.discord_user_id,
        "expected_local_note_count": request.expected_local_note_count,
        "minimum_authoritative_card_count": (request.minimum_authoritative_card_count),
        "profile_name": request.expected_profile_name,
        "registration_state_sha256": registration_digest,
        "schema_version": 2,
        "source_inventory_sha256": source_inventory_sha256,
        "source_runtime_id": account.anki_runtime_id,
        "target_id": request.expected_target_id,
        "target_snapshot_sha256": target_digest,
    }
    return _sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _require_server_download_proof(
    result: object,
    *,
    mode: AnkiSyncMode,
    reset_local_media: bool | None = None,
) -> None:
    if mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
        if reset_local_media is not False:
            raise ValueError("media proof requires reset_local_media=false")
    elif reset_local_media is not None:
        raise ValueError("collection proof cannot carry a media reset decision")
    if not isinstance(result, AnkiSyncResult) or result.mode is not mode:
        raise AdministrationConflictError(
            "recovery runtime did not prove its server-download operation"
        )
    raw_mode = result.result.get("mode")
    raw_output = result.result.get("sync_output")
    if not result.job_id.strip() or not isinstance(raw_output, Mapping):
        raise AdministrationConflictError(
            "recovery runtime returned invalid server-download proof"
        )
    if mode is AnkiSyncMode.SERVER_DOWNLOAD_COLLECTION:
        valid = (
            set(result.result) == {"mode", "sync_output"}
            and raw_mode == mode.value
            and valid_server_download_collection_sync_output(raw_output)
        )
    elif mode is AnkiSyncMode.SERVER_DOWNLOAD_MEDIA:
        valid = (
            set(result.result) == {"mode", "sync_output"}
            and raw_mode == mode.value
            and valid_server_download_media_sync_output(
                raw_output,
                reset_local_media=reset_local_media,
            )
        )
    else:
        raise ValueError("unsupported server-download proof mode")
    if not valid:
        raise AdministrationConflictError(
            "recovery runtime returned incomplete server-download proof"
        )


def _require_media_reset_proof(value: object) -> None:
    if (
        not isinstance(value, Mapping)
        or set(value)
        != {
            "local_media_empty",
            "local_media_reset",
            "media_database_removed",
            "network_accessed",
        }
        or value.get("local_media_empty") is not True
        or value.get("local_media_reset") is not True
        or value.get("media_database_removed") is not True
        or value.get("network_accessed") is not False
    ):
        raise AdministrationConflictError(
            "recovery runtime returned incomplete local-media reset proof"
        )


def _audit_referenced_media(
    client: AnkiGatewaySyncClient,
    *,
    renew_lease: Callable[[], None],
) -> _MediaAudit:
    renew_lease()
    note_ids = _id_list(client.invoke("findNotes", {"query": ""}))
    references: set[str] = set()
    for start in range(0, len(note_ids), _MEDIA_AUDIT_BATCH_SIZE):
        renew_lease()
        batch = list(note_ids[start : start + _MEDIA_AUDIT_BATCH_SIZE])
        rows = client.invoke("notesInfo", {"notes": batch})
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise AdministrationConflictError(
                "Anki returned an invalid media-audit note inventory"
            )
        for row in rows:
            if not isinstance(row, Mapping):
                raise AdministrationConflictError(
                    "Anki returned an invalid media-audit note"
                )
            raw_fields = row.get("fields")
            if not isinstance(raw_fields, Mapping):
                raise AdministrationConflictError(
                    "Anki returned invalid media-audit fields"
                )
            fields: dict[str, str] = {}
            for name, raw_field in raw_fields.items():
                if (
                    not isinstance(name, str)
                    or not isinstance(raw_field, Mapping)
                    or not isinstance(raw_field.get("value"), str)
                ):
                    raise AdministrationConflictError(
                        "Anki returned invalid media-audit fields"
                    )
                fields[name] = str(raw_field["value"])
            references.update(
                reference.filename
                for reference in extract_local_media_references(fields)
            )

    renew_lease()
    available = _string_set(client.invoke("getMediaFilesNames", {"pattern": "*"}))
    if not references.issubset(available):
        raise AdministrationConflictError(
            "destination media audit found missing referenced files"
        )
    inventory: list[tuple[str, str, int]] = []
    ordered = tuple(sorted(references))
    for filename in ordered:
        renew_lease()
        encoded = client.invoke(
            "retrieveMediaFile",
            {"filename": filename},
        )
        if not isinstance(encoded, str):
            raise AdministrationConflictError(
                "destination media audit found an unretrievable referenced file"
            )
        if len(encoded) > _MAX_MEDIA_FILE_BASE64_CHARACTERS:
            raise AdministrationConflictError(
                "destination referenced media file exceeds the audit size limit"
            )
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise AdministrationConflictError(
                "destination media audit found invalid referenced file content"
            ) from exc
        if len(content) > _MAX_MEDIA_FILE_BYTES:
            raise AdministrationConflictError(
                "destination referenced media file exceeds the audit size limit"
            )
        inventory.append(
            (
                _sha256_text(filename),
                hashlib.sha256(content).hexdigest(),
                len(content),
            )
        )
    renew_lease()
    digest = _sha256_text(json.dumps(inventory, sort_keys=True, separators=(",", ":")))
    return _MediaAudit(
        inventory_sha256=digest,
        referenced_count=len(ordered),
        retrievable_count=len(inventory),
    )


def _recovery_result_json(
    *,
    recovery: ServerDownloadRecoveryRecord,
    downloaded: ProfileRecoveryInspection,
    media_audit: _MediaAudit,
    discarded_mutation_ids: tuple[str, ...],
    discarded_auto_split_mutation_ids: tuple[str, ...],
    superseded_sync_job_count: int,
) -> str:
    return json.dumps(
        {
            "collection_card_count": downloaded.local_card_count,
            "collection_inventory_sha256": downloaded.inventory_sha256,
            "collection_note_count": downloaded.local_note_count,
            "destination_runtime_id": recovery.destination_runtime_id,
            "discarded_auto_split_mutation_count": len(
                discarded_auto_split_mutation_ids
            ),
            "discarded_auto_split_mutation_ids_sha256": (
                ordered_identifier_set_sha256(discarded_auto_split_mutation_ids)
            ),
            "discarded_mutation_count": len(discarded_mutation_ids),
            "discarded_mutation_ids_sha256": (
                ordered_identifier_set_sha256(discarded_mutation_ids)
            ),
            "media_inventory_sha256": media_audit.inventory_sha256,
            "referenced_media_count": media_audit.referenced_count,
            "retrievable_media_count": media_audit.retrievable_count,
            "schema_version": 2,
            "superseded_sync_job_count": superseded_sync_job_count,
            "target_card_count": downloaded.target_card_count,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _parse_recovery_result(value: str) -> dict[str, Any]:
    try:
        result = json.loads(value)
    except json.JSONDecodeError as exc:
        raise AdministrationConflictError(
            "completed server recovery receipt is invalid"
        ) from exc
    if not isinstance(result, dict) or result.get("schema_version") not in {1, 2}:
        raise AdministrationConflictError(
            "completed server recovery receipt is invalid"
        )
    return result


def _legacy_result(
    recovery: ServerDownloadRecoveryRecord,
    result: Mapping[str, object],
) -> ProfileRecoveryResult:
    inspection = ProfileRecoveryInspection(
        app_user_id=recovery.app_user_id,
        account_id=recovery.account_id,
        runtime_id=recovery.destination_runtime_id,
        profile_name=recovery.profile_name,
        target_id=recovery.target_id,
        deck_name=recovery.deck_name,
        model_name=recovery.model_name,
        local_note_count=int(cast(Any, result["downloaded_note_count"])),
        local_card_count=int(cast(Any, result["downloaded_card_count"])),
        target_card_count=int(cast(Any, result["target_card_count"])),
        target_deck_present=True,
        target_model_present=True,
        inventory_sha256=recovery.collection_inventory_sha256,
        authorization_sha256=recovery.authorization_sha256,
        destination_runtime_id=recovery.destination_runtime_id,
        destination_pvc_name=recovery.destination_pvc_name,
    )
    return ProfileRecoveryResult(
        inspection=inspection,
        recovery_job_id=recovery.sync_job_id,
        phase=recovery.phase,
        downloaded=True,
        media_complete=False,
        media_inventory_sha256="",
        referenced_media_count=0,
        retrievable_media_count=0,
        discarded_mutation_count=int(cast(Any, result["discarded_mutation_count"])),
        discarded_mutation_ids_sha256=str(result["discarded_mutation_ids_sha256"]),
        discarded_auto_split_mutation_count=int(
            cast(Any, result["discarded_auto_split_mutation_count"])
        ),
        discarded_auto_split_mutation_ids_sha256=str(
            result["discarded_auto_split_mutation_ids_sha256"]
        ),
        superseded_sync_job_count=0,
    )


def _failure(error: Exception) -> AnkiUserSyncFailure:
    raw_code = getattr(error, "code", "")
    code = getattr(raw_code, "value", raw_code)
    retryable = getattr(error, "retryable", True)
    return AnkiUserSyncFailure(
        message=str(error) or type(error).__name__,
        error_code=str(code or ""),
        error_type=type(error).__name__,
        retryable=retryable if isinstance(retryable, bool) else True,
    )


def _target_from_profile(
    profile: StudyProfile,
    *,
    app_user_id: int,
    account_id: str,
) -> StudyTarget:
    return StudyTarget(
        target_id=profile.profile_id,
        app_user_id=app_user_id,
        anki_account_id=account_id,
        display_name=profile.display_name,
        source_language=profile.source_language,
        target_language=profile.target_language,
        language_pack_id=profile.language_pack_id,
        card_template_id=profile.card_template_id,
        deck_name=profile.deck_name,
        lookup_deck_name=profile.lookup_deck_name,
        model_name=profile.model_name,
        enabled=True,
        default_for_language=profile.is_default,
        guild_id=profile.guild_id,
        channel_id=profile.channel_id,
        created_at="",
        updated_at="",
        example_difficulty=profile.example_difficulty,
    )


def _target_matches_profile(
    target: StudyTarget | None,
    *,
    profile: StudyProfile,
    app_user_id: int,
    account_id: str,
) -> bool:
    return target is not None and (
        target.target_id == profile.profile_id
        and target.app_user_id == app_user_id
        and target.anki_account_id == account_id
        and target.display_name == profile.display_name
        and target.source_language == profile.source_language
        and target.target_language == profile.target_language
        and target.language_pack_id == profile.language_pack_id
        and target.card_template_id == profile.card_template_id
        and target.deck_name == profile.deck_name
        and target.lookup_deck_name == profile.lookup_deck_name
        and target.model_name == profile.model_name
        and target.enabled
        and target.default_for_language == profile.is_default
        and target.guild_id == profile.guild_id
        and target.channel_id == profile.channel_id
    )
